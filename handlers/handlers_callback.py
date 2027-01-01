#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
handlers_callback.py - معالج الأزرار (v9.7.32-BOT-KICKED-CLEANUP)
=====================================================================
🆕 v9.7.32-BOT-KICKED-CLEANUP:
    🟢 FIX-KICK-CLEANUP-1: حذف تلقائي لمنشورات القناة عند طرد البوت.
        • عند Forbidden → القناة تُحظر (banned=1) كما هو
        • 🆕 حذف فوري لكل posts WHERE channel_db_id=? AND published=0
        • _notify_channel_owner_kicked يُخبر المالك بعدد المنشورات المحذوفة
        • السبب: منشورات قناة مطرود منها لا تُنشر أبداً — حذفها يمنع
          تراكم dead tuples + يمنع ظهور تحذير "منشورات فشلت 3 مرات+"

🆕 v9.7.31-BOT-METRICS-AWARE — محفوظ:
    🟢 NEW-1: _show_metrics_dashboard يقرأ من 3 مصادر.
    🟢 NEW-2: _read_bot_metrics() — lazy import.
    🟢 NEW-3: _read_posts_count_from_db().

🆕 v9.7.30-FREE-PLAN-BYPASS — محفوظ.
🆕 v9.7.29-BACKUP-BLOCKING-FIX — محفوظ.
🆕 v9.7.28-CONTEST-JOIN-FIX — محفوظ.

🛠️ FIX (Plans Collision) — محفوظ:
    - _handle_buy_subscription: شرط AND price > 0.
=====================================================================
"""
import asyncio, importlib, logging, json, time, shutil, os, re, gzip
import zlib
import html as _html, sys, inspect
from datetime import timedelta, datetime, timezone
from pathlib import Path
from typing import Dict, Tuple, Set, List, Optional


def _is_valid_gzip_backup(path: Path) -> bool:
    """Read a gzip artifact to EOF so its trailer/CRC is verified."""
    try:
        with gzip.open(path, "rb") as stream:
            while stream.read(1024 * 1024):
                pass
        return True
    except (OSError, EOFError, zlib.error):
        return False

from telegram import (InlineKeyboardButton, InlineKeyboardMarkup,
                      LabeledPrice, ChatPermissions)
from telegram.ext import ChatMemberHandler
from telegram.error import BadRequest, RetryAfter, Forbidden

from config import CONFIG, PATHS
from database import DB, TimeUtils, internal_cache

try:
    from database_analytics import color_emoji
except ImportError:
    def color_emoji(value, thresholds=(30.0, 70.0), inverse=False):
        try: v = float(value)
        except (TypeError, ValueError): return "⚪"
        low, high = thresholds
        if inverse: return "🟢" if v <= low else ("🟡" if v <= high else "🔴")
        return "🟢" if v >= high else ("🟡" if v >= low else "🔴")

try:
    from utils import (
        safe_send, is_authorized_in_group, get_text,
        StateManager, UserState, KeyboardFactory, CB,
        get_ram_usage, SmartCache, TranslationManager,
        SECURITY_TOGGLE_MAP, NEW_SECURITY_DEFAULTS,
        get_security_settings as bridge_get_security_settings,
        invalidate_security_settings_cache as bridge_invalidate_sec_cache,
    )
    _SECURITY_BRIDGE_AVAILABLE = True
except ImportError:
    try:
        from .utils import (
            safe_send, is_authorized_in_group, get_text,
            StateManager, UserState, KeyboardFactory, CB,
            get_ram_usage, SmartCache, TranslationManager,
            SECURITY_TOGGLE_MAP, NEW_SECURITY_DEFAULTS,
            get_security_settings as bridge_get_security_settings,
            invalidate_security_settings_cache as bridge_invalidate_sec_cache,
        )
        _SECURITY_BRIDGE_AVAILABLE = True
    except ImportError:
        from utils import (
            safe_send, is_authorized_in_group, get_text,
            StateManager, UserState, KeyboardFactory, CB,
            get_ram_usage, SmartCache, TranslationManager,
        )
        _SECURITY_BRIDGE_AVAILABLE = False
        SECURITY_TOGGLE_MAP: Dict[str, str] = {
            "links": "delete_links", "mentions": "mentions",
            "forward": "delete_forwarded", "video": "delete_videos",
            "audio": "delete_audio", "anim": "delete_animation",
            "doc": "delete_documents", "sticker": "delete_stickers",
            "service": "delete_service", "poll": "delete_polls",
            "game": "delete_games", "voice": "delete_voice",
            "videonote": "delete_video_note", "nsfw": "nsfw_enabled",
            "at_channel": "delete_at_channel",
            "tg_scheme": "delete_tg_scheme",
            "button_links": "delete_button_links",
            "emails": "delete_emails",
            "protected_any": "delete_protected_any",
            "postbot": "delete_postbot_pattern",
            "flood": "antiflood_enabled", "slow": "slow_mode",
            "night": "night_mode_enabled", "welcome": "welcome_enabled",
            "goodbye": "goodbye_enabled",
            "approve_join": "auto_approve_join",
            "reject_join": "auto_reject_join",
            "banned_words": "delete_banned_words",
            "warn": "warn_enabled",
        }
        NEW_SECURITY_DEFAULTS: Dict[str, int] = {
            "delete_at_channel": 0, "delete_tg_scheme": 1,
            "delete_button_links": 1, "delete_emails": 0,
            "delete_protected_any": 0, "delete_postbot_pattern": 0,
        }
        async def bridge_get_security_settings(chat_id):  # type: ignore
            return {}
        def bridge_invalidate_sec_cache(chat_id=None):  # type: ignore
            return None

try:
    from utils import PUBLISH_RATE_LIMITER
except ImportError:
    try: from utils import RATE_LIMITER as PUBLISH_RATE_LIMITER
    except ImportError:
        class _NullLimiter:
            async def acquire(self): return
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
        PUBLISH_RATE_LIMITER = _NullLimiter()

try:
    from cache import (user_cache, invalidate_user_cache, posts_cache,
                       settings_cache)
except ImportError:
    class _DummyUserCache:
        async def get(self, uid): return None
        async def get_or_load(self, uid, db):
            try: return await db.get_start_data(uid) or {}
            except Exception: return {}
        async def invalidate(self, uid=None): return
    class _DummyPostsCache:
        async def invalidate(self, *a, **k): return
    class _DummySettingsCache:
        async def get_security(self, cid): return None
        async def set_security(self, cid, v): return
        async def invalidate_security(self, cid=None): return
        async def get_auto_reply_settings(self, cid): return None
        async def set_auto_reply_settings(self, cid, v): return
        async def invalidate_auto_reply(self, cid=None): return
    user_cache = _DummyUserCache()
    posts_cache = _DummyPostsCache()
    settings_cache = _DummySettingsCache()
    async def invalidate_user_cache(uid): return

try:
    from .handlers_command import CommandHandlers, _invalidate_force_sub_cache
except ImportError:
    from handlers_command import CommandHandlers, _invalidate_force_sub_cache

logger = logging.getLogger(__name__)

_BACKUP_TIMEOUT_SECONDS = float(
    getattr(CONFIG, 'BACKUP_TIMEOUT_SECONDS', 300.0))

# 🆕 v9.7.33-PG-RESTORE: استعادة النسخ على PostgreSQL من داخل البوت
# (قفل يمنع استعادتين متوازيتين + مهلة تنفيذ 15 دقيقة)
_PG_RESTORE_LOCK = asyncio.Lock()
_PG_RESTORE_TIMEOUT_SECONDS = 900.0

try:
    from .handlers_callback_base import (
        _ANALYTICS_ALIASES, CONTEST_DURATIONS, MAX_CAPTION_LENGTH,
        MAX_MESSAGE_LENGTH, MAX_BACKUPS, MAX_CONCURRENT_PUBLISH,
        MAX_PUBLISH_DELAY_SECONDS, MAX_TG_FILE_SIZE, CALLBACK_MIN_INTERVAL,
        RATE_LIMIT_WINDOW, RATE_LIMIT_CLEANUP_EVERY, ADMIN_PAGE_SIZE,
        SEC_AUTH_CACHE_TTL, PUBLISH_ACQUIRE_TIMEOUT, SEC_SETTINGS_CACHE_TTL,
        SEC_STATS_CACHE_TTL, LOG_CHANNEL_MENU_CACHE_TTL,
        SUCCESS_RATE_GOOD_THRESHOLD, SUCCESS_RATE_WARN_THRESHOLD,
        DEFAULT_SUCCESS_RATE, SEC_AUTH_CACHE_MAX_SIZE, POST_COUNT_CACHE_TTL,
        POST_COUNT_CACHE_MAX_SIZE, _BOLD_MD_PATTERN, _VALID_URL_PATTERN,
        _PRIMARY_OWNER_ID, _CONTEXT_KEYS_TO_CLEAR, _CANCEL_EXTRA_KEYS,
        GROUP_NUMBER_EMOJIS, _KNOWN_CB_PREFIXES, _trans, _fmt,
        _group_number, _is_primary_owner, _row_to_dict, _coerce_int,
        _coerce_float, _safe_str, _md_to_html, _log_channel_cache_key,
        _is_valid_url, _mask_id, _make_user_cache_keys)
except ImportError:
    from handlers_callback_base import (
        _ANALYTICS_ALIASES, CONTEST_DURATIONS, MAX_CAPTION_LENGTH,
        MAX_MESSAGE_LENGTH, MAX_BACKUPS, MAX_CONCURRENT_PUBLISH,
        MAX_PUBLISH_DELAY_SECONDS, MAX_TG_FILE_SIZE, CALLBACK_MIN_INTERVAL,
        RATE_LIMIT_WINDOW, RATE_LIMIT_CLEANUP_EVERY, ADMIN_PAGE_SIZE,
        SEC_AUTH_CACHE_TTL, PUBLISH_ACQUIRE_TIMEOUT, SEC_SETTINGS_CACHE_TTL,
        SEC_STATS_CACHE_TTL, LOG_CHANNEL_MENU_CACHE_TTL,
        SUCCESS_RATE_GOOD_THRESHOLD, SUCCESS_RATE_WARN_THRESHOLD,
        DEFAULT_SUCCESS_RATE, SEC_AUTH_CACHE_MAX_SIZE, POST_COUNT_CACHE_TTL,
        POST_COUNT_CACHE_MAX_SIZE, _BOLD_MD_PATTERN, _VALID_URL_PATTERN,
        _PRIMARY_OWNER_ID, _CONTEXT_KEYS_TO_CLEAR, _CANCEL_EXTRA_KEYS,
        GROUP_NUMBER_EMOJIS, _KNOWN_CB_PREFIXES, _trans, _fmt,
        _group_number, _is_primary_owner, _row_to_dict, _coerce_int,
        _coerce_float, _safe_str, _md_to_html, _log_channel_cache_key,
        _is_valid_url, _mask_id, _make_user_cache_keys)

try:
    _CONTEXT_KEYS_TO_CLEAR = list(_CONTEXT_KEYS_TO_CLEAR)
    for _extra_key in ('sched_ch', 'panel_chat', 'pending_action'):
        if _extra_key not in _CONTEXT_KEYS_TO_CLEAR:
            _CONTEXT_KEYS_TO_CLEAR.append(_extra_key)
except Exception:
    pass

try:
    from .callback_security import (
        SecurityCallbacks,
        set_metrics_inc as _sec_set_metrics_inc,
        set_safe_edit as _sec_set_safe_edit,
        _check_sec_auth, _invalidate_sec_auth_cache,
        _prune_sec_auth_cache, _set_sec_chat, _resolve_sec_chat_id,
    )
except ImportError:
    from callback_security import (
        SecurityCallbacks,
        set_metrics_inc as _sec_set_metrics_inc,
        set_safe_edit as _sec_set_safe_edit,
        _check_sec_auth, _invalidate_sec_auth_cache,
        _prune_sec_auth_cache, _set_sec_chat, _resolve_sec_chat_id,
    )

_ANALYTICS_BUTTONS_DIRECT_MAP: Dict[str, str] = {
    "growth_30d_btn": "user_growth", "top_channels_btn": "top_channels",
    "publish_stats_btn": "publish_stats",
    "channels_rate_btn": "channels_rate",
    "subscriptions_btn": "subscriptions",
    "pool_live_btn": "pool", "slow_queries_btn": "slow",
    "export_excel_btn": "export",
}
try:
    if isinstance(_ANALYTICS_ALIASES, dict):
        _ANALYTICS_ALIASES = {**_ANALYTICS_ALIASES,
                              **_ANALYTICS_BUTTONS_DIRECT_MAP}
    else:
        _ANALYTICS_ALIASES = dict(_ANALYTICS_BUTTONS_DIRECT_MAP)
    logger.info("✅ ANALYTICS-ALIASES-MERGE: %d مفتاح",
                len(_ANALYTICS_ALIASES))
except Exception as _e:
    _ANALYTICS_ALIASES = dict(_ANALYTICS_BUTTONS_DIRECT_MAP)
    logger.warning("⚠️ ANALYTICS-ALIASES-MERGE: %s", _e)


ACTIVE_TASKS: Set[asyncio.Task] = set()
_publish_semaphore = asyncio.Semaphore(MAX_CONCURRENT_PUBLISH)
_post_count_cache = SmartCache(ttl=POST_COUNT_CACHE_TTL,
                               max_size=POST_COUNT_CACHE_MAX_SIZE)
_MAX_INLINE_SLEEP = 30.0
_KICKED_NOTIFY_DEBOUNCE = 300
_CB_USER_COUNTER_MAX = 100_000
_CONTROL_CHARS_MAP = {i: ' ' for i in range(0x20)}
_CONTROL_CHARS_MAP[0x7f] = ' '

_MEMBERSHIP_DEBOUNCE_SECONDS = 30.0
_MEMBERSHIP_DEBOUNCE_STALE_AGE = _MEMBERSHIP_DEBOUNCE_SECONDS * 20
_MEMBERSHIP_OUT_STATUSES = frozenset(('left', 'kicked'))
_MEMBERSHIP_IN_STATUSES = frozenset(('member', 'administrator'))
_membership_recent_reports: Dict[int, float] = {}
_membership_table_created = False

_MAX_TASKS_PER_USER = 5
_user_active_tasks: Dict[int, Set[asyncio.Task]] = {}


def _is_banned(row_dict) -> bool:
    if not row_dict:
        return False
    try:
        return _coerce_int(row_dict.get('banned'), 0) == 1
    except Exception:
        return False


def _safe_display_name(raw, fallback="?", max_len=35,
                        escape=True) -> str:
    if raw is None or raw == "":
        return fallback if not escape else _html.escape(str(fallback))
    try:
        s = str(raw).translate(_CONTROL_CHARS_MAP)[:max_len]
        return _html.escape(s) if escape else s
    except Exception:
        return fallback if not escape else _html.escape(str(fallback))


def _register_task(user_id: int, task: asyncio.Task) -> bool:
    try:
        user_set = _user_active_tasks.setdefault(user_id, set())
        for t in list(user_set):
            if t.done():
                user_set.discard(t)
        if len(user_set) >= _MAX_TASKS_PER_USER:
            return False
        user_set.add(task)
        ACTIVE_TASKS.add(task)

        def _cleanup(t):
            ACTIVE_TASKS.discard(t)
            s = _user_active_tasks.get(user_id)
            if s is not None:
                s.discard(t)
                if not s:
                    _user_active_tasks.pop(user_id, None)
        task.add_done_callback(_cleanup)
        return True
    except Exception:
        try:
            ACTIVE_TASKS.add(task)
            task.add_done_callback(ACTIVE_TASKS.discard)
        except Exception: pass
        return True


def _build_locked_permissions() -> ChatPermissions:
    try:
        return ChatPermissions(
            can_send_messages=False, can_send_audios=False,
            can_send_documents=False, can_send_photos=False,
            can_send_videos=False, can_send_video_notes=False,
            can_send_voice_notes=False, can_send_polls=False,
            can_send_other_messages=False,
            can_add_web_page_previews=False,
            can_change_info=False, can_invite_users=False,
            can_pin_messages=False)
    except TypeError:
        return ChatPermissions(
            can_send_messages=False, can_send_media_messages=False,
            can_send_polls=False, can_send_other_messages=False,
            can_add_web_page_previews=False,
            can_change_info=False, can_invite_users=False,
            can_pin_messages=False)


def _build_unlocked_permissions() -> ChatPermissions:
    try:
        return ChatPermissions(
            can_send_messages=True, can_send_audios=True,
            can_send_documents=True, can_send_photos=True,
            can_send_videos=True, can_send_video_notes=True,
            can_send_voice_notes=True, can_send_polls=True,
            can_send_other_messages=True,
            can_add_web_page_previews=True,
            can_change_info=False, can_invite_users=True,
            can_pin_messages=False)
    except TypeError:
        return ChatPermissions(
            can_send_messages=True, can_send_media_messages=True,
            can_send_polls=True, can_send_other_messages=True,
            can_add_web_page_previews=True,
            can_change_info=False, can_invite_users=True,
            can_pin_messages=False)


def _extract_updates_channel_link(ch_raw):
    if not ch_raw: return "", None, False
    try: s = str(ch_raw).strip()
    except Exception: return "", None, False
    if not s: return "", None, False
    if s.startswith('@'): s = s[1:]
    for prefix in ("https://t.me/", "http://t.me/",
                   "https://telegram.me/", "http://telegram.me/",
                   "t.me/", "telegram.me/"):
        if s.lower().startswith(prefix):
            s = s[len(prefix):]; break
    s = s.rstrip('/')
    if '?' in s: s = s.split('?', 1)[0]
    if '#' in s: s = s.split('#', 1)[0]
    s = s.rstrip('/')
    if not s: return "", None, False
    if s.lstrip('-').isdigit(): return s, None, False
    return s, f"https://t.me/{s}", True


_UPDATES_CHANNEL_HEALTH_CACHE: Dict[str, Tuple[dict, float]] = {}
_UPDATES_CHANNEL_HEALTH_TTL = 300.0


def _normalize_updates_channel_key(ch_raw) -> str:
    try:
        s = str(ch_raw or '').strip().lower()
        if s.startswith('@'): s = s[1:]
        return s
    except Exception:
        return ''


async def _check_updates_channel_health(bot, ch_raw):
    now = time.monotonic()
    cache_key = _normalize_updates_channel_key(ch_raw)
    cached = _UPDATES_CHANNEL_HEALTH_CACHE.get(cache_key)
    if cached and now - cached[1] < _UPDATES_CHANNEL_HEALTH_TTL:
        return cached[0]
    report = {
        'status': 'error', 'reason': 'unknown', 'action_required': '',
        'url': None, 'chat_type': None, 'title': None,
        'bot_is_admin': False, 'bot_can_invite': False, 'checked_at': now,
    }
    if not ch_raw:
        report.update({'status': 'empty', 'reason': 'no_channel_set',
                       'action_required': 'set_channel'})
        _UPDATES_CHANNEL_HEALTH_CACHE[cache_key] = (report, now)
        return report
    clean, url, is_username = _extract_updates_channel_link(ch_raw)
    if is_username and url:
        report.update({'status': 'ok', 'reason': 'public_channel',
                       'url': url})
        _UPDATES_CHANNEL_HEALTH_CACHE[cache_key] = (report, now)
        return report
    if not clean or not clean.lstrip('-').isdigit():
        report.update({'status': 'error', 'reason': 'invalid_format',
                       'action_required': 'set_valid_username_or_id'})
        _UPDATES_CHANNEL_HEALTH_CACHE[cache_key] = (report, now)
        return report
    numeric_id = int(clean)
    try:
        chat = await bot.get_chat(numeric_id)
        report['title'] = getattr(chat, 'title', None)
        report['chat_type'] = getattr(chat, 'type', None)
    except Exception as e:
        logger.debug(f"_check_updates_channel_health: get_chat failed: {e}")
        report.update({'status': 'error',
                       'reason': 'bot_cannot_access_channel',
                       'action_required': 'add_bot_to_channel',
                       'url': f"https://t.me/c/{clean.lstrip('-')}"})
        _UPDATES_CHANNEL_HEALTH_CACHE[cache_key] = (report, now)
        return report
    try:
        member = await bot.get_chat_member(numeric_id, bot.id)
        status = getattr(member, 'status', '')
        report['bot_is_admin'] = status in ('administrator', 'creator')
        report['bot_can_invite'] = bool(
            getattr(member, 'can_invite_users', False) or status == 'creator')
    except Exception as e:
        logger.debug(f"_check_updates_channel_health: get_chat_member: {e}")
    invite_url = None; invite_error = None
    try:
        invite = await bot.create_chat_invite_link(chat_id=numeric_id)
        invite_url = getattr(invite, 'invite_link', None)
    except Exception as e:
        invite_error = str(e)[:120]
        logger.debug(f"_check_updates_channel_health: invite: {invite_error}")
    if invite_url:
        report.update({'status': 'ok',
                       'reason': 'private_with_invite_link',
                       'url': invite_url})
    else:
        report['url'] = f"https://t.me/c/{clean.lstrip('-')}"
        if not report['bot_is_admin']:
            report.update({'status': 'warn', 'reason': 'bot_not_admin',
                'action_required': 'promote_bot_with_invite_permission'})
        elif not report['bot_can_invite']:
            report.update({'status': 'warn',
                'reason': 'bot_missing_invite_permission',
                'action_required': 'grant_invite_users_permission'})
        else:
            report.update({'status': 'warn',
                'reason': f'invite_creation_failed: {invite_error}',
                'action_required': 'check_channel_settings'})
    _UPDATES_CHANNEL_HEALTH_CACHE[cache_key] = (report, now)
    return report


def _invalidate_updates_channel_health_cache():
    try: _UPDATES_CHANNEL_HEALTH_CACHE.clear()
    except Exception: pass


def _build_updates_channel_health_warning(report, lang='ar') -> str:
    if not report: return ""
    status = report.get('status', 'error')
    if status in ('ok', 'empty'): return ""
    reason = report.get('reason', '')
    header = "⚠️ <b>تنبيه: قناة التحديثات تحتاج إجراءً</b>"
    if status == 'error':
        header = "🔴 <b>خطأ في قناة التحديثات</b>"
    lines = [header, "━━━━━━━━━━━━━━━━━━━━━━", ""]
    title = report.get('title')
    if title:
        lines.append(f"📢 <b>القناة:</b> {_html.escape(str(title))}")
    else:
        lines.append(f"📢 <b>القناة:</b> "
                     f"<code>{report.get('url') or '?'}</code>")
    lines.append("")
    reason_messages = {
        'bot_cannot_access_channel': (
            "❌ <b>السبب:</b> البوت لا يستطيع الوصول إلى القناة.\n"
            "✅ <b>الحل:</b> أضف البوت إلى القناة كعضو أو مشرف."),
        'bot_not_admin': (
            "❌ <b>السبب:</b> البوت عضو عادي وليس مشرفاً.\n"
            "✅ <b>الحل:</b> ارفع البوت إلى مشرف مع تفعيل صلاحية:\n"
            "   • <b>«دعوة المستخدمين عبر الرابط»</b> (Invite Users)"),
        'bot_missing_invite_permission': (
            "❌ <b>السبب:</b> البوت مشرف لكن بدون صلاحية "
            "«دعوة المستخدمين».\n"
            "✅ <b>الحل:</b> افتح إعدادات القناة → المشرفون → "
            "اختر البوت → فعّل:\n"
            "   • <b>«دعوة المستخدمين عبر الرابط»</b>\n\n"
            "💡 <b>بديل أفضل:</b> اجعل القناة عامة بـ @username."),
        'invalid_format': (
            "❌ <b>السبب:</b> صيغة معرف القناة غير صحيحة.\n"
            "✅ <b>الحل:</b> أدخل @username أو رابط أو ID رقمي."),
    }
    msg = reason_messages.get(reason)
    if msg:
        lines.append(msg)
    elif reason.startswith('invite_creation_failed'):
        lines.append(
            f"❌ <b>السبب:</b> فشل إنشاء رابط الدعوة.\n"
            f"<code>{_html.escape(reason)}</code>\n"
            "✅ <b>الحل:</b> راجع صلاحيات البوت في القناة.")
    else:
        lines.append(f"⚠️ <b>السبب:</b> "
                     f"<code>{_html.escape(reason)}</code>")
    lines.append("")
    lines.append("━━━━━━━━━━━━━━━━━━━━━━")
    lines.append("")
    lines.append(
        "🟡 <i>الرابط الحالي يعمل للأعضاء المضافين فقط. "
        "الأعضاء الجدد لن يستطيعوا الدخول.</i>")
    return "\n".join(lines)


_message_handlers_module = None
_message_handlers_import_attempted = False


def _get_message_handlers_module():
    global _message_handlers_module, _message_handlers_import_attempted
    if _message_handlers_module is not None:
        return _message_handlers_module
    if _message_handlers_import_attempted:
        return None
    _message_handlers_import_attempted = True
    try:
        _message_handlers_module = importlib.import_module("handlers_message")
    except ImportError:
        try:
            _message_handlers_module = importlib.import_module(
                ".handlers_message", package=__package__)
        except (ImportError, TypeError, ValueError):
            _message_handlers_module = None
    return _message_handlers_module


async def _invalidate_message_caches(chat_id=None, user_id=None, reason=""):
    mod = _get_message_handlers_module()
    if mod is None:
        if reason:
            logger.debug("🧹 PERF-CB: handlers_message غير متاح (%s)", reason)
        return
    try:
        inv_sec = getattr(mod, "_invalidate_sec_settings_local", None)
        if callable(inv_sec): inv_sec(chat_id)
    except Exception as e:
        logger.debug("🧹 PERF-CB: inv_sec: %s", e)
    try:
        inv_log = getattr(mod, "_invalidate_group_log_cache", None)
        if callable(inv_log): inv_log(chat_id)
    except Exception as e:
        logger.debug("🧹 PERF-CB: inv_log: %s", e)
    try:
        inv_admin = getattr(mod, "_invalidate_admin_check_cache", None)
        if callable(inv_admin):
            if user_id is not None: inv_admin(chat_id, user_id)
            else: inv_admin(chat_id)
    except Exception as e:
        logger.debug("🧹 PERF-CB: inv_admin: %s", e)
    if reason:
        logger.debug("🧹 PERF-CB: invalidation | chat=%s user=%s | %s",
                     chat_id, user_id, reason)


async def _membership_ensure_table() -> None:
    global _membership_table_created
    if _membership_table_created: return
    try:
        db_type = getattr(DB, "DB_TYPE", "sqlite")
        if db_type == "postgres":
            sql = ("CREATE TABLE IF NOT EXISTS bot_addition_log ("
                   "id BIGSERIAL PRIMARY KEY, chat_id BIGINT NOT NULL, "
                   "chat_title TEXT, chat_type TEXT, chat_username TEXT, "
                   "added_by_id BIGINT NOT NULL, added_by_name TEXT, "
                   "added_by_username TEXT, bot_status TEXT, "
                   "added_at TIMESTAMP NOT NULL)")
        elif db_type == "mysql":
            sql = ("CREATE TABLE IF NOT EXISTS bot_addition_log ("
                   "id BIGINT PRIMARY KEY AUTO_INCREMENT, "
                   "chat_id BIGINT NOT NULL, chat_title VARCHAR(255), "
                   "chat_type VARCHAR(50), chat_username VARCHAR(255), "
                   "added_by_id BIGINT NOT NULL, "
                   "added_by_name VARCHAR(255), "
                   "added_by_username VARCHAR(255), "
                   "bot_status VARCHAR(50), added_at DATETIME NOT NULL"
                   ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4")
        else:
            sql = ("CREATE TABLE IF NOT EXISTS bot_addition_log ("
                   "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                   "chat_id INTEGER NOT NULL, chat_title TEXT, "
                   "chat_type TEXT, chat_username TEXT, "
                   "added_by_id INTEGER NOT NULL, added_by_name TEXT, "
                   "added_by_username TEXT, bot_status TEXT, "
                   "added_at TEXT NOT NULL)")
        await DB.execute(sql)
        _membership_table_created = True
    except Exception as e:
        logger.debug(f"_membership_ensure_table: {type(e).__name__}: {e}")


def _membership_should_send(chat_id):
    if chat_id is None: return False
    now = time.monotonic()
    last = _membership_recent_reports.get(chat_id, 0.0)
    if now - last < _MEMBERSHIP_DEBOUNCE_SECONDS: return False
    _membership_recent_reports[chat_id] = now
    return True


def _membership_prune_reports():
    try:
        now = time.monotonic()
        for k in list(_membership_recent_reports.keys()):
            if (now - _membership_recent_reports[k]
                    > _MEMBERSHIP_DEBOUNCE_STALE_AGE):
                _membership_recent_reports.pop(k, None)
    except Exception: pass


def _membership_safe_html(v, default=""):
    try: return default if v is None else _html.escape(str(v))
    except Exception: return default


def _membership_build_user_link(uid, uname=None):
    try:
        if uname:
            c = str(uname).lstrip('@')
            if c: return f"https://t.me/{c}"
        return f"tg://user?id={uid}"
    except Exception: return f"tg://user?id={uid}"


async def _membership_get_log_channel():
    try:
        if hasattr(DB, 'get_log_channel'):
            v = await DB.get_log_channel()
            if v: return str(v).strip()
    except Exception: pass
    try:
        if hasattr(DB, 'get_setting'):
            v = await DB.get_setting('log_channel', default='')
            if v: return str(v).strip()
    except Exception: pass
    try:
        row = await DB.fetchone(
            "SELECT value FROM settings WHERE key='log_channel' LIMIT 1")
        if row:
            if hasattr(row, 'get'): v = row.get('value')
            elif isinstance(row, (list, tuple)) and len(row) > 0: v = row[0]
            else: v = None
            if v: return str(v).strip()
    except Exception: pass
    return None


async def _membership_save_to_db(chat_id, chat_title, chat_type,
                                  chat_username, added_by_id, added_by_name,
                                  added_by_username, bot_status):
    try:
        await _membership_ensure_table()
        await DB.execute(
            "INSERT INTO bot_addition_log "
            "(chat_id, chat_title, chat_type, chat_username, added_by_id, "
            " added_by_name, added_by_username, bot_status, added_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (chat_id, chat_title or '', chat_type or '', chat_username or '',
             added_by_id, added_by_name or '', added_by_username or '',
             bot_status or '', TimeUtils.sql_iso()))
        return True
    except Exception as e:
        logger.warning(
            "🟡 _membership_save_to_db فشل | chat=%s user=%s: %s",
            chat_id, added_by_id, e)
        return False


def _membership_build_report_text(chat, user, new_status):
    is_ch = (chat.type == "channel")
    emoji = "📡" if is_ch else "👥"
    tname = "قناة" if is_ch else "مجموعة"
    title = _membership_safe_html(chat.title, "بدون اسم")
    uname = getattr(chat, 'username', None)
    auname = getattr(user, 'username', None)
    aname = _membership_safe_html(
        getattr(user, 'full_name', None)
        or getattr(user, 'first_name', None) or "بدون اسم")
    status_lbl = "مشرف ✅" if new_status == "administrator" else "عضو ✅"
    text = (f"🆕 <b>تمت إضافة البوت إلى {tname} جديدة!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{emoji} <b>معلومات {tname}:</b>\n"
            f"   • الاسم: <b>{title}</b>\n"
            f"   • المعرف: <code>{chat.id}</code>\n"
            f"   • النوع: <code>{_membership_safe_html(chat.type or '?')}"
            f"</code>\n"
            f"   • صلاحية البوت: {status_lbl}\n")
    if uname:
        text += f"   • الرابط: https://t.me/{str(uname).lstrip('@')}\n"
    text += (f"\n👤 <b>من أضاف البوت:</b>\n"
             f"   • الاسم: <b>{aname}</b>\n"
             f"   • المعرف: "
             f"{_membership_safe_html('@'+auname if auname else '—')}\n"
             f"   • الـ ID: <code>{user.id}</code>\n"
             f"   • رابط: "
             f"{_membership_build_user_link(user.id, auname)}\n"
             f"\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
             f"🕐 <b>الوقت:</b> "
             f"{_membership_safe_html(TimeUtils.mecca_iso())}")
    return text


def _membership_build_keyboard(chat, user):
    rows = []
    uname = getattr(chat, 'username', None)
    if uname:
        try:
            c = str(uname).lstrip('@')
            if c: rows.append([InlineKeyboardButton(
                "🔗 فتح المحادثة", url=f"https://t.me/{c}")])
        except Exception: pass
    try: rows.append([InlineKeyboardButton(
        "👤 معلومات المُضيف",
        url=_membership_build_user_link(
            user.id, getattr(user, 'username', None)))])
    except Exception: pass
    if not rows: return None
    try: return InlineKeyboardMarkup(rows)
    except Exception: return None


async def _membership_try_get_photo(bot, chat, chat_type):
    try:
        photo = getattr(chat, 'photo', None)
        if photo is not None:
            fid = getattr(photo, 'big_file_id', None)
            if fid: return fid
        if chat_type in ('group', 'supergroup'):
            try:
                full = await bot.get_chat(chat.id)
                photo = getattr(full, 'photo', None)
                if photo is not None:
                    return getattr(photo, 'big_file_id', None)
            except Exception: pass
    except Exception: pass
    return None


async def handle_my_chat_member(update, context):
    result = update.my_chat_member
    if result is None: return
    try:
        old_status = result.old_chat_member.status
        new_status = result.new_chat_member.status
    except Exception: return
    if not (old_status in _MEMBERSHIP_OUT_STATUSES and
            new_status in _MEMBERSHIP_IN_STATUSES): return
    chat, user = result.chat, result.from_user
    if not chat or not user or chat.type == "private": return
    if not _membership_should_send(chat.id): return
    _membership_prune_reports()
    try:
        await _membership_save_to_db(
            chat.id, chat.title or '', chat.type or '',
            getattr(chat, 'username', None), user.id,
            getattr(user, 'full_name', None) or '',
            getattr(user, 'username', None), new_status)
    except Exception as e:
        logger.debug("handle_my_chat_member save: %s", e)
    log_channel = await _membership_get_log_channel()
    if not log_channel: return
    try: text = _membership_build_report_text(chat, user, new_status)
    except Exception: return
    try: keyboard = _membership_build_keyboard(chat, user)
    except Exception: keyboard = None
    photo_id = await _membership_try_get_photo(
        context.bot, chat, chat.type or '')
    sent = False
    if photo_id:
        try:
            await context.bot.send_photo(
                chat_id=log_channel, photo=photo_id, caption=text,
                parse_mode='HTML', reply_markup=keyboard)
            sent = True
        except Exception: sent = False
    if not sent:
        try:
            await context.bot.send_message(
                chat_id=log_channel, text=text, parse_mode='HTML',
                disable_web_page_preview=True, reply_markup=keyboard)
            sent = True
        except Exception: sent = False
    if not sent:
        try:
            await context.bot.send_message(
                chat_id=log_channel, text=text, parse_mode='HTML',
                disable_web_page_preview=True)
        except Exception: pass


def register_membership_handlers(application):
    try:
        application.add_handler(ChatMemberHandler(
            handle_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER),
            group=-1)
        logger.info("✅ ChatMemberHandler مُسجَّل")
    except Exception as e:
        logger.error(f"❌ فشل تسجيل ChatMemberHandler: {e}", exc_info=True)


_metrics = {
    'started_at': time.monotonic(), 'callbacks_total': 0,
    'callbacks_failed': 0, 'callbacks_rate_limited': 0,
    'callbacks_latency': {'<100ms': 0, '100ms-1s': 0, '>1s': 0},
    'top_callbacks': {}, 'auth_cache_hits': 0, 'auth_cache_misses': 0,
    'auth_neg_cache_hits': 0, 'auth_api_failures': 0,
    'publishes_success': 0, 'publishes_failed': 0, 'publishes_forbidden': 0,
    'publishes_rate_limited': 0, 'circuit_opened': 0, 'circuit_blocked': 0}
_TOP_CALLBACKS_MAX = 100


def _metrics_inc(key, delta=1):
    try: _metrics[key] = _metrics.get(key, 0) + delta
    except Exception: pass


def _metrics_top_cb(base_data):
    try:
        top = _metrics['top_callbacks']
        top[base_data] = top.get(base_data, 0) + 1
        if len(top) > _TOP_CALLBACKS_MAX:
            keys = list(top.keys())
            for k in keys[:len(keys) // 2]: top.pop(k, None)
    except Exception: pass


def _metrics_latency(elapsed):
    try:
        b = _metrics['callbacks_latency']
        if elapsed < 0.1: b['<100ms'] += 1
        elif elapsed < 1.0: b['100ms-1s'] += 1
        else: b['>1s'] += 1
    except Exception: pass


def _metrics_snapshot():
    try:
        snap = dict(_metrics)
        snap['top_callbacks'] = dict(_metrics.get('top_callbacks', {}))
        snap['callbacks_latency'] = dict(
            _metrics.get('callbacks_latency', {}))
        snap['uptime_seconds'] = int(
            time.monotonic() - snap.get('started_at', time.monotonic()))
        return snap
    except Exception: return {}


def _metrics_reset():
    try:
        for k in ('callbacks_total', 'callbacks_failed',
                  'callbacks_rate_limited', 'auth_cache_hits',
                  'auth_cache_misses', 'auth_neg_cache_hits',
                  'auth_api_failures', 'publishes_success',
                  'publishes_failed', 'publishes_forbidden',
                  'publishes_rate_limited', 'circuit_opened',
                  'circuit_blocked'):
            _metrics[k] = 0
        _metrics['callbacks_latency'] = {'<100ms': 0,
                                          '100ms-1s': 0, '>1s': 0}
        _metrics['top_callbacks'] = {}
        _metrics['started_at'] = time.monotonic()
    except Exception: pass


# 🆕 v9.7.31: قراءة _BOT_METRICS من bot.py + DB fallback

def _read_bot_metrics() -> Dict:
    """🆕 v9.7.31: قراءة _BOT_METRICS من bot.py v5.6.37+."""
    try:
        import bot as _bot_mod
        m = getattr(_bot_mod, "_BOT_METRICS", None)
        if isinstance(m, dict):
            return dict(m)
    except Exception as e:
        logger.debug(f"_read_bot_metrics: {e}")
    return {}


async def _read_posts_count_from_db(hours: int = 24) -> Optional[int]:
    """Read the number of posts published in the requested window."""
    from post_metrics import read_posts_count_from_db

    return await read_posts_count_from_db(DB, hours=hours)

class CircuitBreaker:
    __slots__ = ('failures', 'threshold', 'recovery', 'opened_at',
                 '_half_open_in_flight', '_half_open_started',
                 'last_activity')
    HALF_OPEN_TIMEOUT = 60.0

    def __init__(self, threshold=5, recovery=300.0):
        self.failures = 0; self.threshold = threshold
        self.recovery = recovery; self.opened_at = 0.0
        self._half_open_in_flight = False
        self._half_open_started = 0.0
        self.last_activity = time.monotonic()

    @property
    def state(self):
        if self.failures < self.threshold: return "closed"
        if time.monotonic() - self.opened_at < self.recovery: return "open"
        return "half_open"

    def is_open(self):
        if self.failures < self.threshold: return False
        if time.monotonic() - self.opened_at < self.recovery: return True
        if self._half_open_in_flight:
            if (time.monotonic() - self._half_open_started
                    > self.HALF_OPEN_TIMEOUT):
                self._half_open_in_flight = False
            else: return True
        self._half_open_in_flight = True
        self._half_open_started = time.monotonic()
        return False

    def record_success(self):
        self.failures = 0; self._half_open_in_flight = False
        self.last_activity = time.monotonic()

    def record_failure(self):
        prev = self.failures; self.failures += 1
        self._half_open_in_flight = False
        self.last_activity = time.monotonic()
        if self.failures >= self.threshold:
            self.opened_at = time.monotonic()
        if self.failures >= self.threshold and prev < self.threshold:
            _metrics_inc('circuit_opened')

    def record_permanent_failure(self):
        prev = self.failures; self.failures = self.threshold
        self.opened_at = time.monotonic()
        self._half_open_in_flight = False
        self.last_activity = time.monotonic()
        if prev < self.threshold: _metrics_inc('circuit_opened')

    def release_half_open(self):
        self._half_open_in_flight = False
        self.last_activity = time.monotonic()


_publish_circuits: Dict[int, CircuitBreaker] = {}
_CIRCUIT_STALE_AGE = 3600.0


def _get_publish_circuit(ch_db_id):
    cb = _publish_circuits.get(ch_db_id)
    if cb is None:
        cb = CircuitBreaker(threshold=5, recovery=300.0)
        _publish_circuits[ch_db_id] = cb
    return cb


def _prune_publish_circuits():
    try:
        now = time.monotonic()
        for ch_id in list(_publish_circuits.keys()):
            cb = _publish_circuits.get(ch_id)
            if cb is None: continue
            if cb.state == "closed" and cb.failures == 0:
                _publish_circuits.pop(ch_id, None); continue
            if now - cb.last_activity > _CIRCUIT_STALE_AGE:
                _publish_circuits.pop(ch_id, None)
    except Exception: pass


def _match_cb(data, *candidates):
    if not data: return False
    for c in candidates:
        if c is None or c == "": continue
        if data == c: return True
    return False


def _clear_lang_cache_local(context):
    mod = sys.modules.get('handlers_message')
    if mod is None:
        for n in list(sys.modules.keys()):
            if n == 'handlers_message' or n.endswith('.handlers_message'):
                mod = sys.modules[n]; break
    if mod is None:
        try: mod = importlib.import_module('handlers_message')
        except ImportError:
            try:
                mod = importlib.import_module('.handlers_message',
                                              package=__package__)
            except (ImportError, TypeError, ValueError): mod = None
    if mod is not None:
        _clc = getattr(mod, 'clear_lang_cache', None)
        if callable(_clc):
            try: _clc(context); return
            except Exception: pass
    try:
        if context is not None and hasattr(context, 'user_data'):
            for _k in ('lang', 'translation_cache',
                       'cached_translations', 'last_translation'):
                context.user_data.pop(_k, None)
    except Exception: pass


def _apply_auto_reply_status_icons(kb, enabled, admins_only,
                                    enabled_label, admins_label):
    try:
        e = "✅" if int(enabled or 0) == 1 else "❌"
        a = "✅" if int(admins_only or 0) == 1 else "❌"
        new_rows = []
        for row in kb.inline_keyboard:
            nr = []
            for btn in row:
                cb = btn.callback_data or ""
                if cb.startswith("auto_reply_toggle"):
                    nr.append(InlineKeyboardButton(f"{e} {enabled_label}",
                        callback_data=cb))
                elif cb.startswith("auto_reply_admins"):
                    nr.append(InlineKeyboardButton(f"{a} {admins_label}",
                        callback_data=cb))
                else: nr.append(btn)
            new_rows.append(nr)
        return InlineKeyboardMarkup(new_rows)
    except Exception: return kb


def _patch_auto_reply_back(kb, chat_id):
    try:
        new_rows = []
        for row in kb.inline_keyboard:
            nr = []
            for btn in row:
                cb = btn.callback_data or ""
                if cb == "back":
                    nr.append(InlineKeyboardButton(
                        btn.text, callback_data=f"{CB.GRP_SET}:{chat_id}"))
                else: nr.append(btn)
            new_rows.append(nr)
        return InlineKeyboardMarkup(new_rows)
    except Exception: return kb


async def _render_auto_reply_menu(query, context, chat_id, lang):
    try:
        context.user_data['auto_chat'] = chat_id
        settings = await DB.get_auto_reply_settings(chat_id) or {}
        if not isinstance(settings, dict):
            settings = _row_to_dict(settings) or {}
        try:
            kb = KeyboardFactory.build("auto_reply",
                                        chat_id=chat_id, lang=lang)
        except Exception:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                KeyboardFactory.get_text("back", lang),
                callback_data=f"{CB.GRP_SET}:{chat_id}")]])
        enabled_lbl = await _trans('auto_reply_toggle', lang, "🔄 On/Off")
        admins_lbl = await _trans('auto_reply_admins', lang,
                                   "👤 Admins only")
        kb = _apply_auto_reply_status_icons(
            kb,
            _coerce_int(settings.get('enabled', 0)),
            _coerce_int(settings.get('only_admins', 0)),
            enabled_lbl, admins_lbl)
        kb = _patch_auto_reply_back(kb, chat_id)
        await safe_edit(query,
            await _trans('auto_reply_title', lang, "🤖"),
            reply_markup=kb, bot=context.bot)
    except Exception as e:
        logger.error(f"_render_auto_reply_menu: {e}", exc_info=True)
        try:
            await safe_edit(query,
                await _trans('error_occurred', lang, "❌"),
                bot=context.bot)
        except Exception: pass


# 🆕 v9.7.32 FIX-KICK-CLEANUP-1: deleted_count param
async def _notify_channel_owner_kicked(context, ch_db_id, deleted_count: int = 0):
    """
    🆕 v9.7.32: يُخبر المالك بأن البوت طُرد من قناته.

    Args:
        context: PTB context
        ch_db_id: channel_db_id (id في user_channels)
        deleted_count: عدد المنشورات المحذوفة تلقائياً (posts unpublished)
    """
    notify_key = f"_kicked_notify_{ch_db_id}"
    try:
        try:
            now = time.monotonic()
            last = context.bot_data.get(notify_key, 0)
            if now - last < _KICKED_NOTIFY_DEBOUNCE: return
        except Exception: now = time.monotonic()
        row = await DB.fetchone(
            "SELECT user_id, channel_name FROM user_channels WHERE id=?",
            (ch_db_id,))
        if not row: return
        rd = _row_to_dict(row) or {}
        owner_id = rd.get('user_id'); ch_name = rd.get('channel_name') or '?'
        if not owner_id: return

        text = ("⚠️ <b>تنبيه: البوت طُرد من قناتك</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"📡 <b>{_html.escape(str(ch_name))}</b>\n\n")
        if deleted_count > 0:
            text += (
                f"🗑️ <b>حُذف {deleted_count} منشور</b> غير منشور\n"
                f"<i>(لن تُنشر أبداً — البوت مطرود من القناة)</i>\n\n")
        else:
            text += "ℹ️ لا توجد منشورات معلّقة.\n\n"
        text += (
            "🔄 <b>لإعادة التفعيل:</b>\n"
            "1️⃣ أضف البوت للقناة مجدداً\n"
            "2️⃣ امنحه صلاحية النشر\n"
            "3️⃣ أضف منشوراتك مرة أخرى\n\n"
            "ℹ️ لن يحاول البوت النشر حتى تُعيد تفعيلها.")
        try:
            await safe_send(context.bot, owner_id, text, parse_mode='HTML')
            try: context.bot_data[notify_key] = now
            except Exception: pass
        except Exception: pass
    except Exception: pass


def _prune_kicked_notify_state(context, now):
    if context is None: return 0
    bd = getattr(context, 'bot_data', None)
    if not isinstance(bd, dict): return 0
    thr = _KICKED_NOTIFY_DEBOUNCE * 10
    try:
        for k in [k for k in list(bd.keys())
                  if k.startswith("_kicked_notify_")]:
            try:
                ts = bd.get(k, 0)
                if isinstance(ts, (int, float)) and now - ts > thr:
                    del bd[k]
            except Exception: pass
    except Exception: pass


async def _invalidate_log_channel_menu_cache(chat_id):
    try:
        await internal_cache.invalidate(_log_channel_cache_key(chat_id))
    except Exception: pass
    try:
        await internal_cache.invalidate(f"group_log_{chat_id}")
    except Exception: pass
    try:
        await _invalidate_message_caches(
            chat_id=chat_id, reason="log_channel_change")
    except Exception as e:
        logger.debug("🧹 PERF-CB: log_channel invalidation: %s", e)


async def _get_log_channel_menu_data(chat_id):
    cache_key = _log_channel_cache_key(chat_id)
    cached = await internal_cache.get(cache_key)
    if cached is not None: return cached
    current = None; effective = None
    try: current = await DB.get_group_log_channel(chat_id)
    except Exception: pass
    if not current:
        try: effective = await DB.get_log_channel()
        except Exception: pass
    share_count = 0; share_names = []
    if current:
        try:
            others = await DB.get_groups_sharing_log_channel(
                current, exclude_group_id=chat_id)
            if others:
                share_count = len(others)
                for o in others[:3]:
                    if isinstance(o, dict):
                        name = (o.get('chat_name')
                                or f"Group {o.get('chat_id', '?')}")
                    else: name = f"Group {_safe_str(o)}"
                    share_names.append(str(name))
        except Exception: pass
    data = {'current': current, 'effective': effective,
            'share_count': share_count, 'share_names': share_names}
    await internal_cache.set(cache_key, data,
                              ttl=LOG_CHANNEL_MENU_CACHE_TTL)
    return data


async def _safe_answer(query, text=None, show_alert=False):
    if not query: return False
    try:
        await query.answer(text or "", show_alert=show_alert)
        return True
    except Exception as e:
        logger.debug(f"_safe_answer: {type(e).__name__}: {e}")
        return False


async def safe_edit(query, text, reply_markup=None, parse_mode="HTML",
                    bot=None, clear_markup=False):
    if not query or not query.message:
        if bot and query and query.from_user:
            try:
                await bot.send_message(
                    chat_id=query.from_user.id, text=text or "...",
                    reply_markup=reply_markup, parse_mode=parse_mode)
                return True
            except Exception: pass
        return False
    if not text or not str(text).strip(): text = "..."
    else: text = str(text)
    if clear_markup and reply_markup is None:
        reply_markup = InlineKeyboardMarkup([])
    try:
        await query.edit_message_text(
            text, reply_markup=reply_markup, parse_mode=parse_mode)
        return True
    except BadRequest as e:
        em = str(e).lower()
        if "message is not modified" in em:
            return True
        elif "message is too long" in em:
            cid = query.message.chat_id
            try: await query.message.delete()
            except Exception: pass
            try:
                if bot:
                    await bot.send_message(
                        chat_id=cid, text=text, reply_markup=reply_markup,
                        parse_mode=parse_mode)
                    return True
                return False
            except Exception: return False
        elif ("query is too old" in em
              or "message to edit not found" in em):
            return False
        elif "can't parse entities" in em:
            logger.warning(
                "⚠️ safe_edit parse failed — fallback to plain | %.80s",
                text)
            try:
                await query.edit_message_text(
                    text, reply_markup=reply_markup, parse_mode=None)
                return True
            except Exception as e2:
                logger.debug("safe_edit plain fallback: %s", e2)
                return False
        elif "message text is empty" in em:
            try:
                await query.edit_message_text(
                    "...", reply_markup=reply_markup)
                return True
            except Exception: return False
        return False
    except Exception: return False


_sec_set_metrics_inc(_metrics_inc)
_sec_set_safe_edit(safe_edit)
logger.info("🔗 SEC-EXTRACT: injected metrics_inc + safe_edit")


async def safe_delete_message(qm):
    try:
        if hasattr(qm, 'message') and qm.message:
            await qm.message.delete()
        elif qm: await qm.delete()
    except Exception: pass


async def _is_channel_owner(user_id, channel_db_id):
    try: return await DB.is_channel_owner(user_id, channel_db_id)
    except Exception: return False


async def _is_group_owner(user_id, chat_id):
    try:
        if hasattr(DB, 'is_group_owner'):
            return await DB.is_group_owner(user_id, chat_id)
        if hasattr(DB, 'get_user_groups'):
            groups = await DB.get_user_groups(user_id)
            for g in (groups or []):
                gd = _row_to_dict(g)
                if gd and gd.get('chat_id') == chat_id: return True
        return False
    except Exception: return False


def _clear_context_keys(context, extra_keys=None):
    for k in _CONTEXT_KEYS_TO_CLEAR: context.user_data.pop(k, None)
    if extra_keys:
        for k in extra_keys: context.user_data.pop(k, None)


def _ensure_bot_start_time(context):
    if 'start_time' not in context.bot_data:
        context.bot_data['start_time'] = time.monotonic()


async def _invalidate_post_count_cache(channel_db_id):
    try: await _post_count_cache.delete(f"post_count_{channel_db_id}")
    except Exception: pass


async def _invalidate_after_channel_change(user_id, channel_db_id=None,
                                            invalidate_posts=True):
    keys = _make_user_cache_keys(user_id, channel_db_id)
    for k in keys:
        try: await internal_cache.invalidate(k)
        except Exception: pass
    try: await invalidate_user_cache(user_id)
    except Exception: pass
    if invalidate_posts and channel_db_id is not None:
        try: await posts_cache.invalidate(channel_db_id)
        except Exception: pass
        await _invalidate_post_count_cache(channel_db_id)


def _format_channel_rate_line(ch):
    published = _coerce_int(ch.get('published'), 0)
    failed = _coerce_int(ch.get('failed'), 0)
    total = _coerce_int(ch.get('total'), 0)
    attempted = _coerce_int(ch.get('attempted'), published + failed)
    pending = _coerce_int(ch.get('pending'), max(0, total - attempted))
    success_rate = _coerce_float(ch.get('success_rate'),
                                  DEFAULT_SUCCESS_RATE)
    completion_rate = _coerce_float(
        ch.get('completion_rate'),
        (published / total * 100) if total > 0 else 0.0)
    color = color_emoji(success_rate,
        (SUCCESS_RATE_WARN_THRESHOLD, SUCCESS_RATE_GOOD_THRESHOLD))
    name = _html.escape(str(ch.get('name') or '?')[:25])
    line = f"{color} <b>{name}</b>\n"
    line += f"   🎯 {published}/{attempted}  ❌ {failed}  ({success_rate}%)\n"
    if pending > 0:
        line += (f"   📈 {published}/{total}  ⏳ {pending}  "
                 f"({completion_rate}%)\n")
    line += "\n"
    return line


class CallbackHandlers:

    RATE_LIMIT_PER_MINUTE = 30
    PUBLISH_DELAY_SECONDS = 0.2
    PUBLISH_BATCH_SIZE = 10

    @staticmethod
    async def _user_can_publish(user_id: int) -> bool:
        if _is_primary_owner(user_id):
            return True
        try:
            if await DB.has_active_subscription(user_id):
                return True
        except Exception as e:
            logger.debug(f"_user_can_publish has_active: {e}")
        try:
            free_sub = await DB.fetchval(
                "SELECT 1 FROM subscriptions s "
                "JOIN plans p ON s.plan_id = p.id "
                "WHERE s.user_id = ? AND p.price = 0 LIMIT 1",
                (user_id,))
            if free_sub is not None:
                return True
        except Exception as e:
            logger.debug(f"_user_can_publish free_fallback: {e}")
        return False

    @staticmethod
    async def handle(update, context):
        query = update.callback_query
        if not query: return
        user = query.from_user
        if not user or not user.id:
            await _safe_answer(query, "❌", show_alert=True); return
        data = query.data
        if not data:
            await _safe_answer(query); return
        user_id = user.id
        now_time = time.monotonic()
        _metrics_inc('callbacks_total')
        last_cb_key = f"last_cb_{user_id}"
        last_time = context.user_data.get(last_cb_key, 0)
        if now_time - last_time < CALLBACK_MIN_INTERVAL:
            await _safe_answer(query, "⚠️"); return
        context.user_data[last_cb_key] = now_time
        ucc = context.user_data.get("_cb_user_counter", 0) + 1
        context.user_data["_cb_user_counter"] = ucc
        if ucc % RATE_LIMIT_CLEANUP_EVERY == 0:
            CallbackHandlers._cleanup_user_data(context)
        cb_count = context.bot_data.get("_cb_counter", 0) + 1
        context.bot_data["_cb_counter"] = cb_count
        if cb_count % 500 == 0:
            try: _prune_publish_circuits()
            except Exception: pass
            try: _prune_sec_auth_cache(now_time)
            except Exception: pass
            try: _prune_kicked_notify_state(context, now_time)
            except Exception: pass
        rate_key = f"rate_{user_id}"
        rate_data = context.user_data.get(rate_key)
        if (not rate_data or
                now_time - rate_data.get('reset', 0) > RATE_LIMIT_WINDOW):
            rate_data = {'count': 0, 'reset': now_time}
        rate_data['count'] = rate_data.get('count', 0) + 1
        context.user_data[rate_key] = rate_data
        if rate_data['count'] > CallbackHandlers.RATE_LIMIT_PER_MINUTE:
            _metrics_inc('callbacks_rate_limited')
            await _safe_answer(query, "⚠️", show_alert=True); return
        await _safe_answer(query)
        start_time = time.monotonic()
        _ensure_bot_start_time(context)
        try: lang = await DB.get_user_language(user_id) or 'ar'
        except Exception: lang = 'ar'

        try:
            handled = await CallbackHandlers._handle_parameterized(
                update, context, query, user_id, lang, data)
            if handled: return
        except Exception as e:
            if data.startswith(("buy_sub_", "buy_gift:")):
                logger.error(
                    "❌ invoice callback failed; propagating to durable update "
                    "retry handler | update_id=%s data=%s",
                    getattr(update, "update_id", None), data, exc_info=True,
                )
                _metrics_inc('callbacks_failed')
                raise
            logger.error(f"❌ param outer: {e}", exc_info=True)
            _metrics_inc('callbacks_failed')
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass
            return
        base_data = data
        if ':' in data:
            parts = data.split(':', 1)
            if parts[0] in _KNOWN_CB_PREFIXES: base_data = parts[0]
        _metrics_top_cb(base_data)
        try:
            if base_data in (CB.MAIN, CB.BACK):
                StateManager.clear(user_id); _clear_context_keys(context)
                ok = await CallbackHandlers._show_main_menu_inline(
                    query, context, user_id)
                if not ok: await CommandHandlers.start(update, context)
                return
            if base_data == CB.CANCEL:
                StateManager.clear(user_id)
                _clear_context_keys(context,
                                    extra_keys=list(_CANCEL_EXTRA_KEYS))
                try: await query.edit_message_reply_markup(reply_markup=None)
                except Exception: pass
                return
            if base_data == CB.HELP:
                StateManager.clear(user_id)
                await CommandHandlers.help_command(update, context); return
            if base_data == CB.TRIAL:
                if await DB.has_used_trial(user_id):
                    await safe_edit(query,
                        await _trans('trial_used', lang, "❌"),
                        bot=context.bot); return
                days = 0
                try: days = _coerce_int(await DB.activate_trial(user_id), 0)
                finally:
                    try: await DB.invalidate_subscription_cache(user_id)
                    except Exception: pass
                if days == -1:
                    text = await _trans('trial_already_longer', lang, "ℹ️")
                elif days > 0:
                    text = await _trans(
                        'trial_activated', lang, "🎉 تم تفعيل التجربة المجانية")
                else:
                    text = await _trans('trial_failed', lang, "❌")
                await safe_edit(query, text, bot=context.bot)
                await invalidate_user_cache(user_id); return
            if base_data == CB.DEVELOPER:
                StateManager.clear(user_id)
                await CommandHandlers.developer(update, context); return
            if base_data == CB.SUBSCRIBE:
                StateManager.clear(user_id)
                await CommandHandlers.subscribe(update, context); return
            if base_data == CB.SUPPORT:
                StateManager.clear(user_id)
                await CommandHandlers.support(update, context); return
            if base_data == CB.LANGUAGE:
                StateManager.clear(user_id)
                await CommandHandlers.language(update, context); return
            if base_data == CB.CHECK_SUB:
                try: _invalidate_force_sub_cache(user_id)
                except Exception: pass
                StateManager.clear(user_id)
                ok = await CallbackHandlers._show_main_menu_inline(
                    query, context, user_id)
                if not ok: await CommandHandlers.start(update, context)
                return
            if base_data == CB.SETTINGS:
                await CallbackHandlers._render_settings(
                    query, context, user_id, lang); return
            if base_data == CB.TOGGLE_AUTO:
                cur = await DB.get_auto_publish_status(user_id)
                await DB.set_auto_publish(user_id, not cur)
                await CallbackHandlers._render_settings(
                    query, context, user_id, lang)
                await invalidate_user_cache(user_id); return
            if base_data == CB.TOGGLE_REC:
                cur = await DB.get_auto_recycle_status(user_id)
                await DB.set_auto_recycle(user_id, not cur)
                await CallbackHandlers._render_settings(
                    query, context, user_id, lang)
                await invalidate_user_cache(user_id); return
            if base_data == CB.PLANS:
                await safe_edit(query,
                    await _trans('plan_selector', lang, "💎"),
                    reply_markup=KeyboardFactory.build("plans", lang=lang),
                    bot=context.bot); return
            if base_data == "gift_plans":
                plans = await DB.get_gift_plans()
                if not plans:
                    await safe_edit(query,
                        await _trans('no_gift_plans', lang, "📭"),
                        bot=context.bot); return
                kb = []
                for p in plans:
                    pd = _row_to_dict(p) or {}
                    kb.append([InlineKeyboardButton(
                        f"🎁 {_safe_str(pd.get('days'), '0')} - "
                        f"{_safe_str(pd.get('price'), '0')} ⭐",
                        callback_data=f"buy_gift:{pd.get('id', 0)}")])
                kb.append([InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.BACK)])
                await safe_edit(query,
                    await _trans('gift_plans_text', lang, "💎"),
                    reply_markup=InlineKeyboardMarkup(kb),
                    bot=context.bot); return
            if base_data == "redeem_gift":
                StateManager.clear(user_id)
                await CommandHandlers.redeem_gift(update, context); return
            if base_data == CB.INVOICES:
                invoices = await DB.get_user_invoices(user_id, 10)
                if not invoices:
                    await safe_edit(query,
                        await _trans('no_invoices', lang, "📭"),
                        bot=context.bot); return
                lines = []
                for inv in invoices:
                    id_ = _row_to_dict(inv) or {}
                    lines.append(f"• #{_safe_str(id_.get('number'))} - "
                                 f"{_safe_str(id_.get('amount'), '0')} ⭐")
                text = (await _trans('invoices_title', lang, "🧾")
                        + "\n\n" + "\n".join(lines))
                await safe_edit(query, text,
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            KeyboardFactory.get_text("back", lang),
                            callback_data=CB.BACK)]]),
                    bot=context.bot); return
            if base_data == CB.REFERRAL:
                await CallbackHandlers._render_referral(
                    query, context, user_id, lang); return
            if base_data == CB.REF_CLAIM:
                days = await DB.claim_referral_reward(user_id)
                text = (_fmt(await _trans('referral_claimed',
                                          lang, "✅ {days}!"),
                             days=days) if days > 0
                        else await _trans('no_rewards', lang, "📭"))
                await safe_edit(query, text,
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            KeyboardFactory.get_text("back", lang),
                            callback_data=CB.REFERRAL)]]),
                    bot=context.bot)
                await invalidate_user_cache(user_id); return
            if base_data == CB.REF_LIST:
                refs = await DB.get_referrals_list(user_id)
                if refs:
                    text = (await _trans('referrals_list', lang, "📋")
                            + "\n\n"
                            + "\n".join(f"{i}. {_mask_id(r)}"
                                        for i, r in enumerate(
                                            refs[:20], 1)))
                else:
                    text = await _trans('no_data', lang, "📭")
                await safe_edit(query, text,
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            KeyboardFactory.get_text("back", lang),
                            callback_data=CB.REFERRAL)]]),
                    bot=context.bot); return
            if base_data in (CB.REM_TOGGLE_SUB, CB.REM_TOGGLE_DAILY,
                             CB.REM_TOGGLE_WEEKLY):
                await CallbackHandlers._handle_reminder_toggle(
                    query, context, user_id, lang, base_data); return
            if base_data == CB.REMINDER:
                await CallbackHandlers._render_reminder(
                    query, context, user_id, lang); return
            if base_data == CB.REM_SET_DAYS:
                StateManager.set(user_id, UserState.WAIT_REM_DAYS)
                await safe_edit(query,
                    await _trans('send_days_btn', lang, "📅"),
                    bot=context.bot); return
            if base_data == "rem_lang":
                StateManager.set(user_id, UserState.WAIT_REM_LANG)
                await safe_edit(query,
                    await _trans('choose_language', lang, "🌐"),
                    parse_mode='HTML', bot=context.bot); return
            if base_data == CB.TRANSLATION:
                await CallbackHandlers._render_translation_menu(
                    query, context, user_id, lang); return
            if base_data == CB.TRANS_OFF:
                await DB.set_user_language(user_id, 'off')
                await safe_edit(query,
                    await _trans('translation_disabled', lang, "✅"),
                    bot=context.bot)
                await invalidate_user_cache(user_id); return
            if base_data == CB.CONTESTS:
                StateManager.clear(user_id)
                await CommandHandlers.contests(update, context); return
            if base_data == CB.CONTEST_WINNERS:
                winners = await DB.get_contest_winners(10)
                if winners:
                    lines = []
                    for w in winners:
                        wd = _row_to_dict(w) or {}
                        lines.append(f"• {_safe_str(wd.get('title'))} - "
                                     f"{_mask_id(wd.get('winner_id'))}")
                    text = (await _trans('winners_title', lang, "🏆")
                            + "\n\n" + "\n".join(lines))
                else:
                    text = await _trans('no_winners', lang, "📭")
                await safe_edit(query, text,
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            KeyboardFactory.get_text("back", lang),
                            callback_data=CB.BACK)]]),
                    bot=context.bot)
                StateManager.clear(user_id); return
            if base_data == CB.SUPPORT_TICKET:
                StateManager.set(user_id, UserState.SUPPORT_MODE)
                await safe_send(context.bot, user_id,
                    await _trans('send_support_message', lang, "📞")); return

            if base_data == CB.CH_ADD or data == "add_channel":
                has_sub = await CallbackHandlers._user_can_publish(user_id)
                if not has_sub:
                    await safe_edit(query,
                        await _trans('subscription_required', lang, "❌"),
                        bot=context.bot); return
                StateManager.set(user_id, UserState.WAIT_CHANNEL)
                await safe_edit(query,
                    await _trans('send_channel_id', lang, "📡"),
                    bot=context.bot); return
            if base_data == CB.CH_LIST or data == "ch_list":
                await CallbackHandlers._show_channel_list(
                    update, context, query, user_id, lang); return

            if base_data == CB.POST_ADD:
                await CallbackHandlers._handle_post_add(
                    update, context, query, user_id); return
            if base_data == "finish_posts":
                StateManager.clear(user_id)
                await invalidate_user_cache(user_id)
                ok = await CallbackHandlers._show_main_menu_inline(
                    query, context, user_id)
                if not ok:
                    await safe_edit(query,
                        await _trans('post_finish', lang, "✅"),
                        bot=context.bot)
                return
            if base_data == CB.POST_PUB:
                await CallbackHandlers._handle_post_publish(
                    update, context, query, user_id); return
            if base_data == CB.POST_LIST:
                await CallbackHandlers._show_post_list(
                    update, context, query, user_id, lang); return
            if base_data == CB.POST_REC:
                active = await DB.get_active_channel(user_id)
                if active:
                    count = await DB.reset_posts(user_id, active)
                    await _invalidate_after_channel_change(
                        user_id, active)
                    await _invalidate_post_count_cache(active)
                    context.user_data['post_page'] = 0
                    msg = _fmt(
                        await _trans('posts_recycled', lang, "♻️ {count}"),
                        count=count)
                    await safe_send(context.bot, user_id, msg)
                    await CallbackHandlers._show_post_list(
                        update, context, query, user_id, lang)
                else:
                    await safe_edit(query,
                        await _trans('no_active_channel', lang, "❌"),
                        bot=context.bot)
                return
            if base_data == CB.POST_CLEAR:
                active = await DB.get_active_channel(user_id)
                if active:
                    # The DELETE predicate is the atomic guard: if a claim
                    # wins first, its row is preserved; if DELETE wins first,
                    # the publisher's conditional claim affects zero rows.
                    await DB.execute(
                        "DELETE FROM posts WHERE channel_db_id=? "
                        "AND COALESCE(published, 0) <> 2",
                        (active,))
                    active_claims = await DB.fetchval(
                        "SELECT COUNT(*) FROM posts "
                        "WHERE channel_db_id = ? AND published = 2",
                        (active,), default=0)
                    await _invalidate_after_channel_change(
                        user_id, active)
                    await _invalidate_post_count_cache(active)
                    context.user_data['post_page'] = 0
                    if int(active_claims or 0) > 0:
                        await safe_send(
                            context.bot, user_id,
                            "⚠️ تم حذف المنشورات غير المحجوزة. بقي منشور "
                            "قيد الإرسال أو بنتيجة غير مؤكدة، وحافظنا عليه "
                            "لمنع التكرار أو فقدانه.")
                    else:
                        await safe_send(context.bot, user_id,
                            await _trans('posts_cleared', lang, "🧹"))
                    await CallbackHandlers._show_post_list(
                        update, context, query, user_id, lang)
                else:
                    await safe_edit(query,
                        await _trans('no_active_channel', lang, "❌"),
                        bot=context.bot)
                return
            if base_data == CB.PUB_ALL:
                await CallbackHandlers._handle_publish_all(
                    update, context, query, user_id); return
            if base_data == CB.GROUPS:
                await CallbackHandlers._show_groups_list(
                    update, context, query, user_id, lang); return
            if base_data == "updates_channel_btn":
                await CallbackHandlers._show_updates_channel(
                    query, context, user_id, lang); return
            if base_data == CB.ADMIN:
                if not CONFIG.is_developer(user_id):
                    await safe_edit(query,
                        await _trans('unauthorized', lang, "❌"),
                        bot=context.bot); return
                kb = KeyboardFactory.build("admin_panel", lang=lang)
                await safe_edit(query,
                    await _trans('admin_panel', lang, "👑"),
                    reply_markup=kb, bot=context.bot); return

            if data.startswith("log_channel_"):
                await SecurityCallbacks._handle_log_channel(
                    update, context, query, user_id, lang); return
            if data.startswith("sec_"):
                await SecurityCallbacks.handle_security(
                    update, context, query, user_id, lang); return

            if data in ("admin_analytics", "refresh_btn"):
                if not CONFIG.is_developer(user_id):
                    await safe_edit(query,
                        await _trans('unauthorized', lang, "❌"),
                        bot=context.bot); return
                await CallbackHandlers._show_analytics_menu(
                    update, context, query, user_id, lang); return
            if (data.startswith("analytics_")
                    or data in _ANALYTICS_ALIASES):
                if not CONFIG.is_developer(user_id):
                    await safe_edit(query,
                        await _trans('unauthorized', lang, "❌"),
                        bot=context.bot); return
                await CallbackHandlers._handle_analytics(
                    update, context, query, user_id, lang, data); return
            if data.startswith("admin_"):
                if CONFIG.is_developer(user_id):
                    await CallbackHandlers._handle_admin(
                        update, context, query, user_id, lang)
                else:
                    await safe_edit(query,
                        await _trans('unauthorized', lang, "❌"),
                        bot=context.bot)
                return
            if (data.startswith("auto_reply_")
                    or data.startswith("auto_reply_menu:")):
                await CallbackHandlers._handle_auto_reply(
                    update, context, query, user_id, lang); return
            if (data.startswith("sched_open:")
                    or data.startswith("sched_")):
                await CallbackHandlers._handle_schedule(
                    update, context, query, user_id, lang); return
            if (data.startswith("ban_") or data.startswith("act_")
                    or data.startswith("pen_")):
                await CallbackHandlers._handle_advanced_actions(
                    update, context, query, user_id, lang); return
            if data.startswith("contest_duration:"):
                if not CONFIG.is_developer(user_id):
                    await safe_edit(query,
                        await _trans('unauthorized', lang, "❌"),
                        bot=context.bot); return
                duration_key = data.split(":", 1)[1]
                if duration_key not in CONTEST_DURATIONS:
                    await safe_edit(query,
                        await _trans('invalid_data', lang, "❌"),
                        bot=context.bot); return
                _lbl, secs = CONTEST_DURATIONS[duration_key]
                end_dt = TimeUtils.utc_now() + timedelta(seconds=secs)
                label = await _trans(
                    f"contest_duration_{duration_key}", lang, _lbl)
                context.user_data['contest_end_date'] = end_dt.isoformat()
                context.user_data['contest_duration_label'] = label
                context.user_data['contest_duration_seconds'] = secs
                StateManager.set(user_id, UserState.WAIT_CONTEST_TYPE)
                raffle_btn = await _trans(
                    'contest_type_raffle_btn', lang, "🎲 سحب عشوائي")
                quiz_btn = await _trans(
                    'contest_type_quiz_btn', lang, "❓ سؤال وجواب")
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(raffle_btn,
                        callback_data="contest_type_raffle")],
                    [InlineKeyboardButton(quiz_btn,
                        callback_data="contest_type_quiz")],
                    [InlineKeyboardButton(
                        KeyboardFactory.get_text("back", lang),
                        callback_data=CB.ADMIN)]])
                text_template = await _trans(
                    'contest_duration_prompt', lang,
                    "📅 <b>المدة:</b> {label}\n🕐 <b>ينتهي:</b> "
                    "<code>{end}</code>\n\n🎯 <b>اختر نوع المسابقة:</b>")
                text = _fmt(text_template, label=label,
                            end=end_dt.strftime('%Y-%m-%d %H:%M'))
                await safe_edit(query, text, reply_markup=kb,
                    parse_mode='HTML', bot=context.bot); return
            if data == "contest_type_raffle":
                if not CONFIG.is_developer(user_id):
                    await safe_edit(query,
                        await _trans('unauthorized', lang, "❌"),
                        bot=context.bot); return
                c_title = (context.user_data.get(
                    'contest_title') or '').strip()
                c_desc = (context.user_data.get(
                    'contest_desc') or '').strip()
                c_prize = (context.user_data.get(
                    'contest_prize') or '').strip()
                c_end = (context.user_data.get(
                    'contest_end_date') or '').strip()
                c_label = (context.user_data.get(
                    'contest_duration_label') or '').strip()
                cid = await DB.create_contest(
                    creator_id=user_id, title=c_title, description=c_desc,
                    prize=c_prize, end_date=c_end, contest_type='raffle')
                if cid:
                    StateManager.clear(user_id)
                    _clear_context_keys(context)
                    title_line = _html.escape(c_title) if c_title else "—"
                    prize_line = _html.escape(c_prize) if c_prize else "—"
                    label_line = _html.escape(c_label) if c_label else "—"
                    end_line = ""
                    if c_end:
                        try:
                            end_line = _fmt(
                                await _trans('contest_end_line', lang,
                                "🕐 <b>ينتهي:</b> <code>{end}</code>\n"),
                                end=c_end.replace('T', ' ')[:16])
                        except Exception: end_line = ""
                    type_line = await _trans(
                        'contest_type_raffle_label', lang,
                        "🎲 النوع: سحب عشوائي")
                    text = _fmt(await _trans(
                        'contest_created_raffle', lang,
                        "✅ <b>أُنشئت المسابقة!</b>\n\n"
                        "🏆 <b>{title}</b>\n"
                        "🆔 <code>#{id}</code>\n"
                        "🎁 الجائزة: {prize}\n"
                        "{type_line}\n⏱️ المدة: {duration}\n{end_line}"
                        "👥 المشاركون: 0"),
                        title=title_line, id=cid, prize=prize_line,
                        type_line=type_line, duration=label_line,
                        end_line=end_line)
                    await safe_edit(query, text, parse_mode='HTML',
                                    bot=context.bot)
                else:
                    await safe_edit(query,
                        await _trans('contest_create_failed', lang,
                                     "❌ فشل إنشاء المسابقة"),
                        bot=context.bot)
                return
            if data == "contest_type_quiz":
                if not CONFIG.is_developer(user_id):
                    await safe_edit(query,
                        await _trans('unauthorized', lang, "❌"),
                        bot=context.bot); return
                StateManager.set(user_id, UserState.WAIT_CONTEST_QUESTION)
                await safe_edit(query,
                    await _trans('contest_ask_question', lang,
                                 "❓ <b>أرسل السؤال الآن:</b>"),
                    parse_mode='HTML', bot=context.bot); return
            declare_sel = getattr(CB, 'DECLARE_WINNER_SEL',
                                   'declare_winner_sel')
            if (data.startswith("contest_")
                    or data.startswith(declare_sel + ":")):
                await CallbackHandlers._handle_contests(
                    update, context, query, user_id, lang); return
            if data.startswith("lang_"):
                await CallbackHandlers._handle_language_change(
                    update, context, query, user_id); return

            if data == "ch_page_prev":
                context.user_data['channel_page'] = max(0, _coerce_int(
                    context.user_data.get('channel_page'), 0) - 1)
                await CallbackHandlers._show_channel_list(
                    update, context, query, user_id, lang); return
            if data == "ch_page_next":
                context.user_data['channel_page'] = _coerce_int(
                    context.user_data.get('channel_page'), 0) + 1
                await CallbackHandlers._show_channel_list(
                    update, context, query, user_id, lang); return

            if data == "post_page_prev":
                context.user_data['post_page'] = max(0, _coerce_int(
                    context.user_data.get('post_page'), 0) - 1)
                await CallbackHandlers._show_post_list(
                    update, context, query, user_id, lang); return
            if data == "post_page_next":
                context.user_data['post_page'] = _coerce_int(
                    context.user_data.get('post_page'), 0) + 1
                await CallbackHandlers._show_post_list(
                    update, context, query, user_id, lang); return
            if data.startswith("adm_ch_page:"):
                context.user_data['adm_ch_page'] = _coerce_int(
                    data.split(":")[-1], 0)
                await CallbackHandlers._show_admin_channels(
                    update, context, query, user_id, lang); return
            if data.startswith("adm_gr_page:"):
                context.user_data['adm_gr_page'] = _coerce_int(
                    data.split(":")[-1], 0)
                await CallbackHandlers._show_admin_groups(
                    update, context, query, user_id, lang); return
            if data in ("panel_lock", "panel_unlock", "panel_close"):
                await CallbackHandlers._handle_panel(
                    update, context, query, user_id, data, lang); return
            try:
                logger.debug(
                    f"⚠️ unhandled callback | user={user_id} "
                    f"base={base_data!r} data={data!r}")
            except Exception: pass
            await safe_edit(query,
                await _trans('not_available', lang, "⚠️"),
                bot=context.bot)
        except BadRequest as e:
            if "query is too old" not in str(e).lower():
                logger.error(f"❌ BadRequest: {e}", exc_info=True)
        except Exception as e:
            logger.error(f"❌ Callback error: {e}", exc_info=True)
            _metrics_inc('callbacks_failed')
        finally:
            elapsed = time.monotonic() - start_time
            _metrics_latency(elapsed)
            if elapsed > 1.0:
                logger.warning(
                    f"🐢 Slow button {data[:30]} — {elapsed:.2f}s")

    @staticmethod
    def _cleanup_user_data(context):
        try:
            now = time.monotonic()
            keys_to_del = []
            for k, v in list(context.user_data.items()):
                if k.startswith('rate_') and isinstance(v, dict):
                    if now - v.get('reset', 0) > RATE_LIMIT_WINDOW * 5:
                        keys_to_del.append(k)
                elif k.startswith('last_cb_'):
                    if isinstance(v, (int, float)) and now - v > 3600:
                        keys_to_del.append(k)
                elif k.startswith('ars_') and isinstance(v, dict):
                    ts = v.get('_ts', 0)
                    if ts and now - ts > 3600: keys_to_del.append(k)
                elif (k == '_cb_user_counter' and isinstance(v, int)
                      and v > _CB_USER_COUNTER_MAX):
                    context.user_data[k] = 0
            for k in keys_to_del:
                context.user_data.pop(k, None)
        except Exception: pass

    @staticmethod
    async def _show_main_menu_inline(query, context, user_id):
        try:
            try: CallbackHandlers._cleanup_user_data(context)
            except Exception: pass
            try: _prune_kicked_notify_state(context, time.monotonic())
            except Exception: pass
            try: _prune_sec_auth_cache(time.monotonic())
            except Exception: pass
            user_data = None
            try: user_data = await user_cache.get(user_id)
            except Exception: pass
            if not user_data:
                try:
                    if hasattr(user_cache, 'get_or_load'):
                        user_data = await user_cache.get_or_load(
                            user_id, DB)
                    else:
                        user_data = await DB.get_start_data(user_id) or {}
                except Exception:
                    try:
                        user_data = await DB.get_start_data(user_id) or {}
                    except Exception: user_data = {}
            if not isinstance(user_data, dict):
                user_data = _row_to_dict(user_data) or {}
            lang = user_data.get('language', 'ar') or 'ar'
            channel_info = user_data.get('channel_info')
            unpublished_posts = user_data.get('unpublished_posts', 0)
            groups_count = user_data.get('groups_count', 0)
            has_sub = bool(user_data.get('has_subscription', False))
            auto_publish = bool(user_data.get('auto_publish', True))
            auto_recycle = bool(user_data.get('auto_recycle', True))
            ch_display = await _trans('no_active_channel', lang, "-")
            if channel_info and isinstance(channel_info, dict):
                raw_name = channel_info.get('channel_name')
                if raw_name:
                    ch_display = _html.escape(str(raw_name))
            sub_text = (await _trans('subscription_active', lang, "✅")
                        if has_sub else
                        await _trans('subscription_inactive', lang, "❌"))
            try: kb = KeyboardFactory.build("main_menu", lang=lang)
            except Exception:
                kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.BACK)]])
            if CONFIG.is_developer(user_id):
                admin_text = KeyboardFactory.get_text(
                    "admin_panel_btn", lang)
                existing = set()
                for row in kb.inline_keyboard:
                    for btn in row:
                        if btn.callback_data:
                            existing.add(btn.callback_data)
                if CB.ADMIN not in existing:
                    new_rows = [list(row)
                                for row in kb.inline_keyboard]
                    new_rows.append([InlineKeyboardButton(
                        admin_text, callback_data=CB.ADMIN)])
                    kb = InlineKeyboardMarkup(new_rows)
            title = await get_text(
                lang, 'main_menu',
                user_name=f"<code>{user_id}</code>",
                groups_count=groups_count, active_channel=ch_display,
                unpublished_posts=unpublished_posts,
                subscription_status=sub_text,
                auto_publish="✅" if auto_publish else "❌",
                auto_recycle="✅" if auto_recycle else "❌")
            title = _md_to_html(title)
            await safe_edit(query, title, reply_markup=kb,
                parse_mode='HTML', bot=context.bot)
            return True
        except Exception as e:
            logger.error(f"_show_main_menu_inline: {e}", exc_info=True)
            return False

    @staticmethod
    async def _handle_parameterized(update, context, query, user_id, lang, data):
        try:
            if await SecurityCallbacks.handle_parameterized(
                    update, context, query, user_id, lang, data):
                return True
        except Exception as e:
            logger.error(f"❌ security delegation: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang,
                                 "⚠️ حدث خطأ، حاول مرة أخرى"),
                    bot=context.bot)
            except Exception: pass
            return True

        try:
            if data == f"{CB.POST_CLEAR}_confirm":
                active = await DB.get_active_channel(user_id)
                if not active:
                    await safe_edit(query,
                        await _trans('no_active_channel', lang, "❌"),
                        bot=context.bot); return True
                count = await DB.fetchval(
                    "SELECT COUNT(*) FROM posts WHERE channel_db_id=?",
                    (active,), default=0)
                text = (await _trans(
                    'clear_posts_confirm_title', lang, "⚠️")
                        + "\n\n"
                        + _fmt(await _trans(
                            'clear_posts_confirm_body', lang, "{count}"),
                            count=count)
                        + "\n"
                        + await _trans(
                            'clear_posts_confirm_note', lang, ""))
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('yes_clear_all', lang, "🧹"),
                        callback_data=CB.POST_CLEAR)],
                    [InlineKeyboardButton(
                        await _trans('cancel_btn', lang, "❌"),
                        callback_data=CB.POST_LIST)]])
                await safe_edit(query, text, reply_markup=kb,
                    parse_mode='HTML', bot=context.bot); return True
            if data.startswith("post_del_confirm:"):
                post_id = _coerce_int(data.split(":")[-1])
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('yes_delete_post', lang, "🗑️"),
                        callback_data=f"{CB.POST_DEL}:{post_id}")],
                    [InlineKeyboardButton(
                        await _trans('cancel_btn', lang, "❌"),
                        callback_data=CB.POST_LIST)]])
                text = _fmt(await _trans(
                    'delete_post_confirm', lang, "⚠️"), post_id=post_id)
                await safe_edit(query, text, reply_markup=kb,
                    parse_mode='HTML', bot=context.bot); return True
            if data.startswith("ch_del_confirm:"):
                ch_id = _coerce_int(data.split(":")[-1])
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('yes_delete_channel', lang, "🗑️"),
                        callback_data=f"{CB.CH_DEL}:{ch_id}")],
                    [InlineKeyboardButton(
                        await _trans('cancel_btn', lang, "❌"),
                        callback_data=CB.CH_LIST)]])
                await safe_edit(query,
                    await _trans('delete_channel_confirm', lang, "⚠️"),
                    reply_markup=kb, parse_mode='HTML',
                    bot=context.bot); return True
            if data.startswith("grp_del_confirm:"):
                chat_id = _coerce_int(data.split(":")[-1])
                if not await is_authorized_in_group(
                        context.bot, chat_id, user_id):
                    await safe_edit(query,
                        await _trans('no_permission', lang, "❌"),
                        bot=context.bot); return True
                if not await _is_group_owner(user_id, chat_id):
                    await safe_edit(query,
                        await _trans('not_owner', lang, "❌"),
                        bot=context.bot); return True
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('yes_delete_group', lang, "🗑️"),
                        callback_data=f"grp_del:{chat_id}")],
                    [InlineKeyboardButton(
                        await _trans('cancel_btn', lang, "❌"),
                        callback_data=CB.GROUPS)]])
                await safe_edit(query,
                    await _trans('delete_group_confirm', lang, "⚠️"),
                    reply_markup=kb, parse_mode='HTML',
                    bot=context.bot); return True
            if data.startswith("buy_sub_"):
                await CallbackHandlers._handle_buy_subscription(
                    update, context, query, user_id, data, lang)
                return True
            if data.startswith("buy_gift:"):
                await CallbackHandlers._handle_buy_gift(
                    update, context, query, user_id, data, lang)
                return True
            if data.startswith("grp_del:"):
                await CallbackHandlers._handle_group_delete(
                    update, context, query, user_id, data, lang)
                return True
            if data.startswith(CB.CH_SEL + ":"):
                await CallbackHandlers._handle_channel_select(
                    update, context, query, user_id, data, lang)
                return True
            if data.startswith(CB.CH_DEL + ":"):
                await CallbackHandlers._handle_channel_delete(
                    update, context, query, user_id, lang, data)
                return True
            if data.startswith(CB.CH_STATS + ":"):
                await CallbackHandlers._handle_channel_stats(
                    update, context, query, user_id, data, lang)
                return True
            if data.startswith(CB.POST_DEL + ":"):
                await CallbackHandlers._handle_post_delete(
                    update, context, query, user_id, lang, data)
                return True
            if data.startswith(CB.GRP_SET + ":"):
                await CallbackHandlers._handle_group_security(
                    update, context, query, user_id, lang, data)
                return True
            return False
        except BadRequest as e:
            if data.startswith(("buy_sub_", "buy_gift:")):
                logger.error(
                    "❌ invoice callback BadRequest; propagating for durable "
                    "retry | update_id=%s data=%s",
                    getattr(update, "update_id", None), data, exc_info=True,
                )
                raise
            if "query is too old" not in str(e).lower():
                logger.error(f"❌ param BadRequest: {e}", exc_info=True)
            return True
        except Exception as e:
            if data.startswith(("buy_sub_", "buy_gift:")):
                logger.error(
                    "❌ invoice callback failed; propagating for durable "
                    "retry | update_id=%s data=%s",
                    getattr(update, "update_id", None), data, exc_info=True,
                )
                raise
            logger.error(f"❌ param: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('unexpected_error', lang, "❌"),
                    bot=context.bot)
            except Exception: pass
            return True

    @staticmethod
    async def _render_settings(query, context, user_id, lang):
        try:
            s = await DB.get_user_settings_batch(user_id) or {}
            if not isinstance(s, dict): s = _row_to_dict(s) or {}
            auto = "✅" if s.get('auto_publish') else "❌"
            rec = "✅" if s.get('auto_recycle') else "❌"
            kb = KeyboardFactory.build("settings", lang=lang)
            text = await _trans('settings_title', lang, "⚙️")
            auto_label = await _trans('auto_publish_status', lang, "📤")
            rec_label = await _trans('auto_recycle_status', lang, "♻️")
            text = f"{text}\n\n{auto_label}: {auto}\n{rec_label}: {rec}"
            await safe_edit(query, text, reply_markup=kb,
                            bot=context.bot)
        except Exception as e:
            logger.error(f"_render_settings: {e}", exc_info=True)
            await safe_edit(query,
                await _trans('error_occurred', lang, "❌"),
                bot=context.bot)

    @staticmethod
    async def _render_referral(query, context, user_id, lang):
        try:
            stats = await DB.get_referral_stats(user_id) or {}
            if not isinstance(stats, dict):
                stats = _row_to_dict(stats) or {}
            code = await DB.get_referral_code(user_id)
            code_str = str(code) if code else ""
            if code_str.startswith('ref_'):
                code_str = code_str[4:]
            if not code_str:
                logger.warning(
                    "_render_referral: referral code فارغ | user=%s",
                    user_id)
                await safe_edit(query,
                    await _trans('ref_code_error', lang,
                                 "❌ تعذّر إنشاء كود الإحالة"),
                    bot=context.bot)
                return
            link = (f"https://t.me/{CONFIG.BOT_USERNAME}"
                    f"?start=ref_{code_str}")
            title = await _trans('referral_title', lang, "🔗")
            link_label = await _trans('referral_link_label', lang, "📎")
            referred_label = await _trans(
                'referral_referred', lang, "👥")
            available_label = await _trans(
                'referral_available', lang, "🎁")
            text = (f"{title}\n\n{link_label}\n{link}\n\n"
                    f"{referred_label} {stats.get('total', 0)}\n"
                    f"{available_label} {stats.get('available', 0)}")
            back = KeyboardFactory.get_text("back", lang)
            claim = await _trans('ref_claim', lang, "🎁")
            list_l = await _trans('ref_list', lang, "📋")
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(claim,
                    callback_data=CB.REF_CLAIM),
                 InlineKeyboardButton(list_l,
                    callback_data=CB.REF_LIST)],
                [InlineKeyboardButton(back, callback_data=CB.BACK)]])
            await safe_edit(query, text, reply_markup=kb,
                            bot=context.bot)
        except Exception as e:
            logger.error(f"_render_referral: {e}", exc_info=True)
            await safe_edit(query,
                await _trans('error_occurred', lang, "❌"),
                bot=context.bot)

    @staticmethod
    async def _render_reminder(query, context, user_id, lang):
        try:
            settings = await DB.get_reminder_settings(user_id) or {}
            if not isinstance(settings, dict):
                settings = _row_to_dict(settings) or {}
            title = await _trans('reminder_title', lang, "⏰")
            sub_l = await _trans('rem_sub_label', lang, "🔔")
            daily_l = await _trans('rem_daily_label', lang, "📊")
            weekly_l = await _trans('rem_weekly_label', lang, "📈")
            text = (f"{title}\n\n"
                    f"{sub_l}: "
                    f"{'✅' if settings.get('subscription_reminder') else '❌'}\n"
                    f"{daily_l}: "
                    f"{'✅' if settings.get('daily_stats_reminder') else '❌'}\n"
                    f"{weekly_l}: "
                    f"{'✅' if settings.get('weekly_report') else '❌'}")
            await safe_edit(query, text,
                reply_markup=KeyboardFactory.build("reminder", lang=lang),
                bot=context.bot)
        except Exception as e:
            logger.error(f"_render_reminder: {e}", exc_info=True)
            await safe_edit(query,
                await _trans('error_occurred', lang, "❌"),
                bot=context.bot)

    @staticmethod
    async def _handle_reminder_toggle(query, context, user_id, lang,
                                       base_data):
        try:
            settings = await DB.get_reminder_settings(user_id) or {}
            if not isinstance(settings, dict):
                settings = _row_to_dict(settings) or {}
            if base_data == CB.REM_TOGGLE_SUB:
                new_val = not settings.get(
                    'subscription_reminder', False)
                await DB.update_reminder_settings(
                    user_id, subscription_reminder=new_val)
            elif base_data == CB.REM_TOGGLE_DAILY:
                new_val = not settings.get(
                    'daily_stats_reminder', False)
                await DB.update_reminder_settings(
                    user_id, daily_stats_reminder=new_val)
            elif base_data == CB.REM_TOGGLE_WEEKLY:
                new_val = not settings.get('weekly_report', False)
                await DB.update_reminder_settings(
                    user_id, weekly_report=new_val)
            await CallbackHandlers._render_reminder(
                query, context, user_id, lang)
        except Exception as e:
            logger.error(f"_handle_reminder_toggle: {e}", exc_info=True)

    @staticmethod
    async def _render_translation_menu(query, context, user_id, lang):
        try: current_lang = await DB.get_user_language(user_id) or 'ar'
        except Exception: current_lang = 'ar'
        try: langs = TranslationManager.get_available_languages() or {}
        except Exception: langs = {}
        is_off = (current_lang == 'off')
        title = await _trans('translation', lang, "🌐")
        if is_off:
            state_line = await _trans(
                'translation_state_off', lang, "❌")
            hint_line = await _trans(
                'translation_hint_off', lang, "💡")
        else:
            current_name = langs.get(current_lang, current_lang)
            state_line = _fmt(await _trans(
                'translation_state_on', lang, "✅ {name}"),
                name=_html.escape(str(current_name)))
            hint_line = await _trans(
                'translation_hint_on', lang, "💡")
        text = (f"{title}\n━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"{state_line}\n<i>{hint_line}</i>")
        rows = []; current_row = []
        sorted_langs = sorted(langs.items(), key=lambda kv: kv[1])
        for code, name in sorted_langs:
            label = (f"✅ {name}"
                     if (code == current_lang and not is_off)
                     else name)
            current_row.append((label, code))
            if len(current_row) == 2:
                rows.append(current_row); current_row = []
        if current_row: rows.append(current_row)
        kb = [[InlineKeyboardButton(t, callback_data=f"lang_{c}")
               for t, c in row] for row in rows]
        if not is_off:
            kb.append([InlineKeyboardButton(
                await _trans('translation_stop_btn', lang, "❌"),
                callback_data=CB.TRANS_OFF)])
        kb.append([InlineKeyboardButton(
            KeyboardFactory.get_text("back", lang),
            callback_data=CB.BACK)])
        await safe_edit(query, text,
            reply_markup=InlineKeyboardMarkup(kb),
            parse_mode='HTML', bot=context.bot)

    @staticmethod
    async def _handle_language_change(update, context, query, user_id):
        data = query.data or ""
        if not data.startswith("lang_"):
            logger.debug(
                "⚠️ _handle_language_change non-lang_: %r", data)
            return
        lang_set = data[5:]
        valid_langs = {'ar', 'en', 'fr', 'tr', 'zh', 'ru', 'de', 'es',
                       'it', 'pt', 'ja', 'ko', 'fa', 'ur', 'nl', 'pl',
                       'hi', 'off'}
        if lang_set in valid_langs:
            await DB.set_user_language(user_id, lang_set)
            await invalidate_user_cache(user_id)
            try: context.user_data.pop('lang', None)
            except Exception: pass
            try:
                for k in list(context.user_data.keys()):
                    if k.startswith('ars_'):
                        context.user_data.pop(k, None)
            except Exception: pass
            _clear_lang_cache_local(context)
            ok = await CallbackHandlers._show_main_menu_inline(
                query, context, user_id)
            if not ok: await CommandHandlers.start(update, context)
        else:
            lang = await DB.get_user_language(user_id) or 'ar'
            await safe_edit(query,
                await _trans('invalid_data', lang, "❌"),
                bot=context.bot)

    @staticmethod
    async def _handle_buy_subscription(update, context, query, user_id,
                                        data, lang):
        try:
            raw = data[len("buy_sub_"):] if data.startswith("buy_sub_") else ""
            if ':' in raw:
                raw = raw.split(':', 1)[0]
            days = int(raw)
        except (ValueError, IndexError, TypeError):
            await safe_edit(query,
                await _trans('invalid_data', lang, "❌"),
                bot=context.bot); return
        if days <= 0:
            await safe_edit(query,
                await _trans('invalid_data', lang, "❌"),
                bot=context.bot); return

        source_message = getattr(query, "message", None)
        source_chat_id = getattr(source_message, "chat_id", None)
        source_message_id = getattr(source_message, "message_id", None)
        if source_chat_id is not None and source_message_id is not None:
            request_id = (
                f"tgcb:{user_id}:{source_chat_id}:{source_message_id}:{data}"
            )
        else:
            request_id = f"telegram:{getattr(update, 'update_id', None) or getattr(query, 'id', None) or f'fallback:{user_id}:{data}'}"

        # Recover the original invoice first. This allows a retry to resend
        # the same amount and duration even if the plan was later disabled or
        # edited while Telegram's invoice-delivery result was uncertain.
        existing_invoice = await DB.get_invoice_by_request_id(
            request_id, user_id
        )
        plan_lookup_error = None
        if existing_invoice:
            plan_id = existing_invoice.get("plan_id")
            plan = await DB.get_plan_for_invoice(plan_id)
            plan_d = _row_to_dict(plan)
        else:
            plan_d = None
            try:
                # Ignore the free trial plan when resolving paid purchases.
                plan = await DB.fetchone(
                    "SELECT * FROM plans WHERE duration_days = ? "
                    "AND is_active = 1 AND is_gift = 0 AND price > 0 "
                    "ORDER BY id ASC LIMIT 1", (days,))
                plan_d = _row_to_dict(plan)
            except Exception as exc:
                plan_lookup_error = exc

            if not plan_d:
                plan_names = {1: "يوم", 7: "أسبوع", 30: "شهر",
                              90: "3 أشهر", 365: "سنة"}
                plan_name = plan_names.get(days)
                if plan_name:
                    try:
                        plan = await DB.get_plan_by_name(plan_name)
                        plan_d = _row_to_dict(plan)
                    except Exception as exc:
                        if plan_lookup_error is None:
                            plan_lookup_error = exc

        if not plan_d:
            if plan_lookup_error is not None:
                raise RuntimeError(
                    "Could not load subscription plan; retry purchase callback"
                ) from plan_lookup_error
            await safe_edit(query,
                await _trans('plan_not_found', lang, "❌"),
                bot=context.bot); return

        if existing_invoice:
            plan_id = existing_invoice.get("plan_id")
            price = _coerce_int(existing_invoice.get("amount"), 0)
        else:
            plan_id = plan_d.get('id', 0)
            price = _coerce_int(plan_d.get('price'), 0)
        name = plan_d.get('name') or f"{days} days"
        description = plan_d.get('description') or name

        if existing_invoice:
            invoice_number = existing_invoice.get("number")
            invoice_record = existing_invoice
        else:
            invoice_number = await DB.create_invoice(
                user_id, plan_id, price, request_id=request_id,
                duration_days=plan_d.get("duration_days"),
            )
            if not invoice_number:
                await safe_edit(query,
                    await _trans('invoice_failed', lang, "❌"),
                    bot=context.bot); return
            invoice_record = await DB.get_invoice(invoice_number)

        if (not invoice_record
                or invoice_record.get("user_id") != user_id
                or invoice_record.get("plan_id") != plan_id):
            await safe_edit(query,
                await _trans('invoice_failed', lang, "❌"),
                bot=context.bot); return
        if invoice_record.get("status") != "pending":
            await safe_edit(
                query, "✅ تمت معالجة هذه الفاتورة مسبقاً.",
                bot=context.bot,
            )
            return
        # Always use the persisted amount, not the mutable plan price.
        invoice_amount = _coerce_int(invoice_record.get("amount"), 0)
        if invoice_amount <= 0:
            await safe_edit(query,
                await _trans('invoice_failed', lang, "❌"),
                bot=context.bot); return
        try:
            await context.bot.send_invoice(
                chat_id=user_id, title=f"💎 {name}",
                description=description,
                payload=json.dumps({'plan_id': plan_id,
                                    'invoice': invoice_number,
                                    'type': 'subscription'}),
                provider_token="", currency="XTR",
                prices=[LabeledPrice(name, invoice_amount)])
            await safe_delete_message(query)
        except Exception as e:
            logger.error(
                "❌ invoice delivery failed/unknown invoice=%s: %s; "
                "keeping status=pending to avoid rejecting a real payment",
                invoice_number, e, exc_info=True,
            )
            await safe_edit(
                query,
                "⚠️ تعذر تأكيد إرسال الفاتورة؛ ستتم إعادة المحاولة تلقائياً "
                f"باستخدام الفاتورة نفسها ({invoice_number}).",
                bot=context.bot,
            )
            raise

    @staticmethod
    async def _handle_buy_gift(update, context, query, user_id, data, lang):
        try:
            gift_plan_id = int(data.split(":")[-1])
        except (ValueError, IndexError):
            await safe_edit(query,
                await _trans('invalid_data', lang, "❌"),
                bot=context.bot); return

        source_message = getattr(query, "message", None)
        source_chat_id = getattr(source_message, "chat_id", None)
        source_message_id = getattr(source_message, "message_id", None)
        if source_chat_id is not None and source_message_id is not None:
            request_id = (
                f"tgcb:{user_id}:{source_chat_id}:{source_message_id}:{data}"
            )
        else:
            request_id = f"telegram:{getattr(update, 'update_id', None) or getattr(query, 'id', None) or f'fallback:{user_id}:{data}'}"

        existing_invoice = await DB.get_invoice_by_request_id(
            request_id, user_id
        )
        if existing_invoice:
            plan_id = existing_invoice.get("plan_id")
            plan = await DB.get_gift_plan_for_invoice(plan_id)
            plan_d = _row_to_dict(plan)
        else:
            plan = await DB.get_gift_plan(gift_plan_id)
            plan_d = _row_to_dict(plan)

        if not plan_d:
            await safe_edit(query,
                await _trans('plan_not_found', lang, "❌"),
                bot=context.bot); return

        if existing_invoice:
            plan_id = existing_invoice.get("plan_id")
            price = _coerce_int(existing_invoice.get("amount"), 0)
        else:
            plan_id = plan_d.get('id', 0)
            price = _coerce_int(plan_d.get('price'), 0)
        name = plan_d.get('name') or 'Gift'
        description = plan_d.get('description') or "Gift code"

        if existing_invoice:
            invoice_number = existing_invoice.get("number")
            invoice_record = existing_invoice
        else:
            invoice_number = await DB.create_invoice(
                user_id, plan_id, price, request_id=request_id,
                duration_days=plan_d.get("days"),
            )
            if not invoice_number:
                await safe_edit(query,
                    await _trans('invoice_failed', lang, "❌"),
                    bot=context.bot); return
            invoice_record = await DB.get_invoice(invoice_number)

        if (not invoice_record
                or invoice_record.get("user_id") != user_id
                or invoice_record.get("plan_id") != plan_id):
            await safe_edit(query,
                await _trans('invoice_failed', lang, "❌"),
                bot=context.bot); return
        if invoice_record.get("status") != "pending":
            await safe_edit(
                query, "✅ تمت معالجة هذه الفاتورة مسبقاً.",
                bot=context.bot,
            )
            return
        invoice_amount = _coerce_int(invoice_record.get("amount"), 0)
        if invoice_amount <= 0:
            await safe_edit(query,
                await _trans('invoice_failed', lang, "❌"),
                bot=context.bot); return
        try:
            await context.bot.send_invoice(
                chat_id=user_id, title=f"🎁 {name}",
                description=description,
                payload=json.dumps({'gift_plan_id': plan_id,
                                    'invoice': invoice_number,
                                    'type': 'gift'}),
                provider_token="", currency="XTR",
                prices=[LabeledPrice(name, invoice_amount)])
            await safe_delete_message(query)
        except Exception as e:
            logger.error(
                "❌ gift invoice delivery failed/unknown invoice=%s: %s; "
                "keeping status=pending to avoid rejecting a real payment",
                invoice_number, e, exc_info=True,
            )
            await safe_edit(
                query,
                "⚠️ تعذر تأكيد إرسال فاتورة الهدية؛ ستتم إعادة المحاولة "
                f"تلقائياً باستخدام الفاتورة نفسها ({invoice_number}).",
                bot=context.bot,
            )
            raise

    @staticmethod
    async def _handle_group_delete(update, context, query, user_id,
                                    data, lang):
        try: chat_id = int(data.split(":")[-1])
        except (ValueError, IndexError):
            await safe_edit(query,
                await _trans('invalid_data', lang, "❌"),
                bot=context.bot); return
        if not await is_authorized_in_group(
                context.bot, chat_id, user_id):
            await safe_edit(query,
                await _trans('no_permission', lang, "❌"),
                bot=context.bot); return
        if not await _is_group_owner(user_id, chat_id):
            await safe_edit(query,
                await _trans('not_owner', lang, "❌"),
                bot=context.bot); return
        if await DB.delete_group(chat_id):
            try: await _invalidate_log_channel_menu_cache(chat_id)
            except Exception: pass
            await _invalidate_after_channel_change(user_id)
            await safe_edit(query,
                await _trans('group_deleted', lang, "✅"),
                bot=context.bot)
        else:
            await safe_edit(query,
                await _trans('delete_failed', lang, "❌"),
                bot=context.bot)

    @staticmethod
    async def _handle_channel_select(update, context, query, user_id,
                                      data, lang):
        try: ch_id = int(data.split(":")[-1])
        except (ValueError, IndexError):
            await safe_edit(query,
                await _trans('invalid_data', lang, "❌"),
                bot=context.bot); return
        if await DB.set_active_channel(user_id, ch_id):
            await _invalidate_after_channel_change(user_id, ch_id)
            await safe_edit(query,
                await _trans('channel_selected', lang, "✅"),
                bot=context.bot)
        else:
            await safe_edit(query,
                await _trans('channel_select_failed', lang, "❌"),
                bot=context.bot)

    @staticmethod
    async def _handle_channel_delete(update, context, query, user_id,
                                      lang, data):
        try: ch_id = int(data.split(":")[-1])
        except (ValueError, IndexError):
            await safe_edit(query,
                await _trans('invalid_data', lang, "❌"),
                bot=context.bot); return
        if await DB.delete_channel(user_id, ch_id):
            context.user_data['channel_page'] = 0
            await _invalidate_after_channel_change(user_id, ch_id)
            await CallbackHandlers._show_channel_list(
                update, context, query, user_id, lang)
        else:
            await safe_edit(query,
                await _trans('delete_failed', lang, "❌"),
                bot=context.bot)

    @staticmethod
    async def _handle_channel_stats(update, context, query, user_id,
                                     data, lang):
        try: ch_id = int(data.split(":")[-1])
        except (ValueError, IndexError):
            await safe_edit(query,
                await _trans('invalid_data', lang, "❌"),
                bot=context.bot); return
        try:
            stats = await DB.get_channel_stats(user_id, ch_id) or {}
            if not isinstance(stats, dict):
                stats = _row_to_dict(stats) or {}
            text = (f"{await _trans('channel_stats', lang, '📊')}\n\n"
                    f"📝 {stats.get('total', 0)}\n"
                    f"✅ {stats.get('published', 0)}\n"
                    f"⏳ {stats.get('unpublished', 0)}")
        except Exception:
            text = await _trans('error_occurred', lang, "❌")
        await safe_edit(query, text,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.CH_LIST)]]),
            bot=context.bot)

    @staticmethod
    async def _show_channel_list(update, context, query, user_id,
                                  lang=None):
        if not lang: lang = await DB.get_user_language(user_id) or 'ar'
        channels = await DB.get_user_channels(user_id)
        if not channels:
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    KeyboardFactory.get_text("ch_add", lang),
                    callback_data=CB.CH_ADD)],
                [InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.BACK)]])
            await safe_edit(query,
                await _trans('no_channels', lang, "📭"),
                reply_markup=kb, bot=context.bot); return
        page = _coerce_int(context.user_data.get('channel_page'), 0)
        per_page = 5
        total_pages = max(1, (len(channels) + per_page - 1) // per_page)
        if page >= total_pages: page = total_pages - 1
        if page < 0: page = 0
        context.user_data['channel_page'] = page
        page_channels = channels[page * per_page:(page + 1) * per_page]
        start_index = page * per_page
        title = await _trans('your_channels', lang, "📡")
        text = (f"{title} ({len(channels)})\n"
                f"<i>{page + 1}/{total_pages}</i>\n\n")
        kb = []; display_idx = start_index
        for ch in page_channels:
            chd = _row_to_dict(ch) or {}
            ch_id = chd.get('id')
            if ch_id is None: continue
            display_idx += 1
            number = _group_number(display_idx)
            st = "🚫" if _is_banned(chd) else "✅"
            name = _safe_display_name(
                chd.get('channel_name'), f"Channel {display_idx}")
            text += f"{st} {number}  {name}\n"
            kb.append([
                InlineKeyboardButton(f"{number} 📌",
                    callback_data=f"{CB.CH_SEL}:{ch_id}"),
                InlineKeyboardButton(f"{number} 📅",
                    callback_data=f"sched_open:{ch_id}")])
            kb.append([
                InlineKeyboardButton(f"{number} 📊",
                    callback_data=f"{CB.CH_STATS}:{ch_id}"),
                InlineKeyboardButton(f"{number} 🗑️",
                    callback_data=f"ch_del_confirm:{ch_id}")])
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                await _trans('prev_btn', lang, "⬅️"),
                callback_data="ch_page_prev"))
        if page < total_pages - 1:
            nav.append(InlineKeyboardButton(
                await _trans('next_btn', lang, "Next ➡️"),
                callback_data="ch_page_next"))
        if nav: kb.append(nav)
        kb.append([InlineKeyboardButton(
            KeyboardFactory.get_text("ch_add", lang),
            callback_data=CB.CH_ADD)])
        kb.append([InlineKeyboardButton(
            KeyboardFactory.get_text("back", lang),
            callback_data=CB.BACK)])
        await safe_edit(query, text,
            reply_markup=InlineKeyboardMarkup(kb),
            parse_mode='HTML', bot=context.bot)

    @staticmethod
    async def _handle_post_add(update, context, query, user_id):
        lang = 'ar'
        try: lang = await DB.get_user_language(user_id) or 'ar'
        except Exception: pass
        try:
            has_sub = await CallbackHandlers._user_can_publish(user_id)
            active = await DB.get_active_channel(user_id)
            if not has_sub:
                await safe_edit(query,
                    await _trans('subscription_expired', lang, "❌"),
                    bot=context.bot); return
            if not active:
                await safe_edit(query,
                    await _trans('no_active_channel_alert', lang, "❌"),
                    parse_mode='HTML', bot=context.bot); return
            StateManager.set(user_id, UserState.ADDING_POSTS)
            finish_btn = await _trans('finish_btn', lang, "✅")
            await safe_edit(query,
                await _trans('send_posts_prompt', lang, "📥"),
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        finish_btn, callback_data="finish_posts")]]),
                bot=context.bot)
        except Exception as e:
            logger.error(f"❌ _handle_post_add: {e}", exc_info=True)
            await safe_edit(query,
                await _trans('error_occurred', lang, "❌"),
                bot=context.bot)

    @staticmethod
    async def _handle_post_publish(update, context, query, user_id):
        lang = 'ar'
        try: lang = await DB.get_user_language(user_id) or 'ar'
        except Exception: pass
        if not await CallbackHandlers._user_can_publish(user_id):
            await safe_edit(query,
                await _trans('subscription_expired', lang, "❌"),
                bot=context.bot); return
        active = await DB.get_active_channel(user_id)
        if not active:
            await safe_edit(query,
                await _trans('no_channels', lang, "❌"),
                bot=context.bot); return
        raw_result = await DB.get_next_post(active)
        post, was_recycled = CallbackHandlers._unwrap_get_next_post(
            raw_result)
        if not post or not isinstance(post, dict):
            await safe_edit(query,
                await _trans('no_posts', lang, "📭"),
                bot=context.bot); return
        ch_info = await DB.get_channel_info(user_id, active)
        ch_info_d = _row_to_dict(ch_info)
        if not ch_info_d or not ch_info_d.get('channel_id'):
            await safe_edit(query,
                await _trans('channel_info_unavailable', lang, "❌"),
                bot=context.bot); return
        bot = context.bot
        ch_id = ch_info_d['channel_id']
        recycled_flag = was_recycled

        async def _publish_task():
            try:
                async with _publish_semaphore:
                    rate_ok = True
                    try:
                        await asyncio.wait_for(
                            PUBLISH_RATE_LIMITER.acquire(),
                            timeout=PUBLISH_ACQUIRE_TIMEOUT)
                    except asyncio.TimeoutError: rate_ok = False
                    except asyncio.CancelledError: raise
                    except Exception: pass
                    if not rate_ok:
                        await safe_send(bot, user_id,
                            await _trans('publish_failed', lang, "❌"))
                        return
                    result = await CallbackHandlers._publish_single(
                        context, bot, active, ch_id, post)
                if result is True:
                    try:
                        await _invalidate_after_channel_change(
                            user_id, active)
                    except Exception: pass
                    msg = (await _trans(
                        'publish_success_recycled', lang, "✅")
                           if recycled_flag else
                           await _trans('publish_success', lang, "✅"))
                    await safe_send(bot, user_id, msg)
                elif result == "db_pending":
                    await safe_send(
                        bot, user_id,
                        "⚠️ أُرسل المنشور إلى تيليجرام، لكن تعذّر تأكيد "
                        "تحديث حالته في قاعدة البيانات. لا تعاود نشره الآن "
                        "حتى يتم التحقق لتجنب التكرار.")
                else:
                    msg = (await _trans(
                        'publish_failed_recycled', lang, "❌")
                           if recycled_flag else
                           await _trans('publish_failed', lang, "❌"))
                    await safe_send(bot, user_id, msg)
            except Exception as e:
                logger.error(f"❌ _publish_task: {e}", exc_info=True)
                try:
                    msg = _fmt(await _trans(
                        'publish_unexpected_error', lang, "❌"),
                        error=str(e)[:80])
                    await safe_send(bot, user_id, msg)
                except Exception: pass

        task = asyncio.create_task(_publish_task())
        _register_task(user_id, task)
        msg = (await _trans('publish_started_recycled', lang, "✅")
               if was_recycled else
               await _trans('publish_started', lang, "✅"))
        await safe_edit(query, msg, bot=context.bot)

    @staticmethod
    async def _handle_post_delete(update, context, query, user_id,
                                   lang, data):
        try: post_id = int(data.split(":")[-1])
        except (ValueError, IndexError):
            await safe_edit(query,
                await _trans('invalid_data', lang, "❌"),
                bot=context.bot); return
        active = await DB.get_active_channel(user_id)
        if active and await DB.delete_post(user_id, post_id, active):
            await _invalidate_after_channel_change(user_id, active)
            await CallbackHandlers._show_post_list(
                update, context, query, user_id, lang)
        else:
            await safe_edit(query,
                await _trans('delete_failed', lang, "❌"),
                bot=context.bot)

    @staticmethod
    async def _handle_group_security(update, context, query, user_id,
                                      lang, data):
        try:
            chat_id = _coerce_int(data.split(":")[-1])
        except Exception:
            await safe_edit(query,
                await _trans('invalid_data', lang, "❌"),
                bot=context.bot)
            return
        if chat_id == 0:
            await safe_edit(query,
                await _trans('invalid_data', lang, "❌"),
                bot=context.bot)
            return
        fn = (getattr(SecurityCallbacks, 'handle_group_security', None)
              or getattr(SecurityCallbacks, '_show_security_menu', None)
              or getattr(SecurityCallbacks, 'show_security', None))
        if not callable(fn):
            try:
                await safe_edit(query,
                    await _trans('not_available', lang, "⚠️"),
                    bot=context.bot)
            except Exception: pass
            return
        try:
            await fn(update, context, query, user_id, lang)
            return
        except TypeError as te:
            logger.warning(
                "🟡 group_security: signature mismatch, trying legacy: %s",
                te)
        except Exception as e:
            logger.error(
                "❌ group_security modern signature: %s", e, exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass
            return
        try:
            await fn(query, context, user_id, lang)
            return
        except TypeError as te:
            logger.error(
                "❌ group_security legacy signature mismatch: %s", te)
        except Exception as e:
            logger.error(
                "❌ group_security legacy: %s", e, exc_info=True)
        try:
            await safe_edit(query,
                await _trans('not_available', lang, "⚠️"),
                bot=context.bot)
        except Exception: pass

    @staticmethod
    async def _handle_publish_all(update, context, query, user_id):
        lang = 'ar'
        try: lang = await DB.get_user_language(user_id) or 'ar'
        except Exception: pass
        if not await CallbackHandlers._user_can_publish(user_id):
            await safe_edit(query,
                await _trans('subscription_expired', lang, "❌"),
                bot=context.bot); return
        channels = await DB.get_user_channels(user_id)
        if not channels:
            await safe_edit(query,
                await _trans('no_channels_for_publish', lang, "❌"),
                bot=context.bot); return
        task = asyncio.create_task(CallbackHandlers._publish_all(
            context, context.bot, user_id, channels))
        _register_task(user_id, task)
        await safe_edit(query,
            await _trans('publish_all_started', lang, "✅"),
            bot=context.bot)

    @staticmethod
    async def _show_groups_list(update, context, query, user_id, lang):
        try:
            now_t = time.monotonic()
            _prune_sec_auth_cache(now_t)
            _prune_kicked_notify_state(context, now_t)
        except Exception: pass
        groups = await DB.get_user_groups(user_id)
        if not groups:
            back = KeyboardFactory.get_text("back", lang)
            add_bot = await _trans('add_bot_to_group', lang, "➕")
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(add_bot,
                    url=f"https://t.me/{CONFIG.BOT_USERNAME}?startgroup")],
                [InlineKeyboardButton(back, callback_data=CB.BACK)]])
            await safe_edit(query,
                await _trans('no_groups', lang, "📭"),
                reply_markup=kb, bot=context.bot); return
        title = await _trans('groups_title', lang, "👥")
        text = f"{title}\n\n"
        kb = []
        display_idx = 0; first_chat_id = None
        for g in groups:
            gd = _row_to_dict(g) or {}
            gid = gd.get('chat_id')
            if gid is None: continue
            display_idx += 1
            if display_idx == 1: first_chat_id = gid
            status = "⛔" if _is_banned(gd) else "✅"
            number = _group_number(display_idx)
            name = _safe_display_name(
                gd.get('chat_name'), f"Group {gid}")
            text += f"{status} {number} {name}\n"
            sec_label = _fmt(await _trans(
                'group_security_btn', lang, "{number} ⚙️ Security"),
                number=number)
            del_label = _fmt(await _trans(
                'group_delete_btn', lang, "{number} 🗑️ Delete"),
                number=number)
            kb.append([
                InlineKeyboardButton(sec_label,
                    callback_data=f"{CB.GRP_SET}:{gid}"),
                InlineKeyboardButton(del_label,
                    callback_data=f"grp_del_confirm:{gid}")])
        kb.append([InlineKeyboardButton(
            KeyboardFactory.get_text("back", lang),
            callback_data=CB.BACK)])
        await safe_edit(query, text,
            reply_markup=InlineKeyboardMarkup(kb),
            bot=context.bot)

    @staticmethod
    def _unwrap_get_next_post(result):
        if result is None: return None, False
        if isinstance(result, tuple):
            if len(result) == 2:
                post_obj, was_recycled = result
                if post_obj is None:
                    return None, bool(was_recycled)
                as_dict = _row_to_dict(post_obj)
                if as_dict is not None:
                    return as_dict, bool(was_recycled)
                return None, False
            elif len(result) > 2:
                logger.warning(
                    "_unwrap_get_next_post: tuple len=%d غير متوقع",
                    len(result))
                post_obj = result[0]
                as_dict = _row_to_dict(post_obj)
                if as_dict is not None:
                    return as_dict, False
                return None, False
            else:
                return None, False
        as_dict = _row_to_dict(result)
        if as_dict is not None: return as_dict, False
        return None, False

    @staticmethod
    async def _publish_single(context, bot, ch_db_id, ch_tele, post):
        if isinstance(post, tuple) and len(post) == 2:
            post, _ = CallbackHandlers._unwrap_get_next_post(post)
        if not isinstance(post, dict):
            post = _row_to_dict(post)
        if not isinstance(post, dict):
            return False
        circuit = _get_publish_circuit(ch_db_id)
        if circuit.is_open():
            _metrics_inc('circuit_blocked'); return False
        post_id = post.get('id')
        if post_id is None:
            logger.error(
                "❌ manual publish rejected: post id is missing "
                "(channel_db_id=%s)", ch_db_id)
            return False
        claim_attempted = False
        claim_version = None
        delivery_confirmed = False
        try:
            text = post.get('text', '') or ''
            media_type = post.get('media_type')
            media_file_id = post.get('media_file_id')
            supported_media_types = {
                "photo", "video", "document", "audio", "animation",
                "voice", "sticker", "video_note",
            }
            if (
                bool(media_type) != bool(media_file_id)
                or (media_type and media_type not in supported_media_types)
            ):
                logger.error(
                    "MANUAL-PUBLISH-INVALID-MEDIA post=%s type=%s "
                    "has_file_id=%s; refusing to send",
                    post_id, media_type, bool(media_file_id),
                )
                circuit.release_half_open()
                return False
            if not text and not media_type and not media_file_id:
                circuit.release_half_open()
                return False

            claim_attempted = True
            claim_kwargs = {}
            if "publish_schedule_marker" in post:
                claim_kwargs.update(
                    expected_schedule_marker=post.get("publish_schedule_marker"),
                    validate_schedule_marker=True,
                )
            claim_kwargs["return_claim_version"] = True
            claimed = await DB.claim_post_for_publish(
                post_id, ch_db_id, **claim_kwargs)
            if not claimed:
                circuit.release_half_open()
                logger.info(
                    "MANUAL-PUBLISH-SKIPPED post=%s channel=%s; "
                    "another publisher owns it or it is no longer pending",
                    post_id, ch_db_id,
                )
                return False
            if type(claimed) is not int or claimed < 0:
                logger.critical(
                    "MANUAL-PUBLISH-CLAIM-VERSION-INVALID post=%s "
                    "channel=%s; claim retained and delivery blocked",
                    post_id, ch_db_id,
                )
                circuit.release_half_open()
                return "db_pending"
            claim_version = claimed
            claim_version_kwargs = {"claim_version": claim_version}

            caption = text[:MAX_CAPTION_LENGTH] if text else None

            async def _send_followup_text(start: int) -> None:
                nonlocal delivery_confirmed
                if not text or start >= len(text):
                    return
                remaining = text[start:]
                for i in range(0, len(remaining), MAX_MESSAGE_LENGTH):
                    chunk = remaining[i:i + MAX_MESSAGE_LENGTH]
                    await bot.send_message(ch_tele, chunk)
                    delivery_confirmed = True
                    if i + MAX_MESSAGE_LENGTH < len(remaining):
                        await asyncio.sleep(0.3)

            delivery_started = await DB.mark_publish_delivery_started(
                post_id, ch_db_id, claim_version=claim_version,
            )
            if not delivery_started:
                logger.error(
                    "MANUAL-PUBLISH-DELIVERY-BLOCKED post=%s channel=%s; "
                    "claim ownership not confirmed",
                    post_id, ch_db_id,
                )
                circuit.release_half_open()
                return "db_pending"

            if media_type == 'photo' and media_file_id:
                await bot.send_photo(ch_tele, media_file_id, caption=caption)
                delivery_confirmed = True
                if text and len(text) > MAX_CAPTION_LENGTH:
                    await _send_followup_text(MAX_CAPTION_LENGTH)
            elif media_type == 'video' and media_file_id:
                await bot.send_video(ch_tele, media_file_id, caption=caption)
                delivery_confirmed = True
                if text and len(text) > MAX_CAPTION_LENGTH:
                    await _send_followup_text(MAX_CAPTION_LENGTH)
            elif media_type == 'document' and media_file_id:
                await bot.send_document(ch_tele, media_file_id, caption=caption)
                delivery_confirmed = True
                if text and len(text) > MAX_CAPTION_LENGTH:
                    await _send_followup_text(MAX_CAPTION_LENGTH)
            elif media_type == 'audio' and media_file_id:
                await bot.send_audio(ch_tele, media_file_id, caption=caption)
                delivery_confirmed = True
                if text and len(text) > MAX_CAPTION_LENGTH:
                    await _send_followup_text(MAX_CAPTION_LENGTH)
            elif media_type == 'voice' and media_file_id:
                await bot.send_voice(ch_tele, media_file_id)
                delivery_confirmed = True
                if text:
                    await _send_followup_text(0)
            elif media_type == 'animation' and media_file_id:
                await bot.send_animation(ch_tele, media_file_id, caption=caption)
                delivery_confirmed = True
                if text and len(text) > MAX_CAPTION_LENGTH:
                    await _send_followup_text(MAX_CAPTION_LENGTH)
            elif media_type == 'sticker' and media_file_id:
                await bot.send_sticker(ch_tele, media_file_id)
                delivery_confirmed = True
                if text:
                    await _send_followup_text(0)
            elif media_type == 'video_note' and media_file_id:
                await bot.send_video_note(ch_tele, media_file_id)
                delivery_confirmed = True
                if text:
                    await _send_followup_text(0)
            else:
                if text and len(text) > MAX_MESSAGE_LENGTH:
                    for i in range(0, len(text), MAX_MESSAGE_LENGTH):
                        await bot.send_message(
                            ch_tele, text[i:i + MAX_MESSAGE_LENGTH])
                        delivery_confirmed = True
                        if i + MAX_MESSAGE_LENGTH < len(text):
                            await asyncio.sleep(0.3)
                else:
                    await bot.send_message(ch_tele, text if text else ".")
                delivery_confirmed = True

            try:
                confirmed = await DB.mark_published_and_advance(
                    ch_db_id, post_id, **claim_version_kwargs)
            except Exception as mark_error:
                logger.critical(
                    "🚨 Telegram accepted manual publish for %s, but "
                    "atomic post/schedule confirmation raised for post=%s: "
                    "%s. Claim retained when transaction did not commit.",
                    ch_tele, post_id, mark_error, exc_info=True)
                circuit.release_half_open()
                return "db_pending"
            if confirmed is not True:
                logger.critical(
                    "🚨 Telegram accepted manual publish for %s, but "
                    "atomic post/schedule confirmation was not confirmed "
                    "for post=%s; claim retained when transaction rolled back.",
                    ch_tele, post_id)
                circuit.release_half_open()
                return "db_pending"
            circuit.record_success()
            _metrics_inc('publishes_success')
            return True
        except RetryAfter as e:
            if delivery_confirmed:
                logger.critical(
                    "PUBLISH-PARTIAL-DELIVERY post=%s channel=%s; "
                    "RetryAfter occurred after a Telegram message was "
                    "accepted; claim retained and retry blocked",
                    post_id, ch_db_id,
                )
                circuit.release_half_open()
                _metrics_inc('publishes_rate_limited')
                return "db_pending"
            delay = e.retry_after
            if isinstance(delay, timedelta):
                delay = delay.total_seconds()
            try: delay = float(delay)
            except (TypeError, ValueError): delay = 5.0
            if delay <= _MAX_INLINE_SLEEP:
                try: await asyncio.sleep(delay)
                except Exception: await asyncio.sleep(5)
            if claim_attempted:
                try:
                    released = await DB.release_post_publish_claim(
                        post_id, ch_db_id, **claim_version_kwargs)
                    if not released:
                        logger.critical(
                            "MANUAL-PUBLISH-RATE-LIMIT-CLAIM-HELD "
                            "post=%s channel=%s; release not confirmed",
                            post_id, ch_db_id,
                        )
                except Exception as release_error:
                    logger.critical(
                        "PUBLISH-CLAIM-RELEASE-FAILED post=%s channel=%s: %s",
                        post_id, ch_db_id, release_error, exc_info=True)
            circuit.release_half_open()
            _metrics_inc('publishes_rate_limited')
            return False
        except Forbidden:
            ban_confirmed = False
            if claim_attempted:
                try:
                    ban_confirmed = await DB.ban_channel_after_publish_forbidden(
                        ch_db_id, post_id,
                        release_claim=not delivery_confirmed,
                        **claim_version_kwargs,
                    )
                except Exception as ban_error:
                    logger.critical(
                        "PUBLISH-FORBIDDEN-ATOMIC-STOP-FAILED "
                        "post=%s channel=%s error=%s; claim retained",
                        post_id, ch_db_id, ban_error, exc_info=True)
            if delivery_confirmed:
                logger.critical(
                    "PUBLISH-PARTIAL-DELIVERY post=%s channel=%s; "
                    "Forbidden occurred after an earlier message was "
                    "accepted; claim retained",
                    post_id, ch_db_id,
                )
            if not ban_confirmed:
                logger.critical(
                    "PUBLISH-FORBIDDEN-CLAIM-HELD post=%s channel=%s; "
                    "channel ban/release was not confirmed",
                    post_id, ch_db_id,
                )

            deleted_count = 0
            if ban_confirmed:
                try:
                    _row = await DB.fetchone(
                        "SELECT COUNT(*) AS cnt FROM posts "
                        "WHERE channel_db_id = ? AND published = 0",
                        (ch_db_id,))
                    deleted_count = int(
                        (_row.get("cnt") if isinstance(_row, dict) else 0) or 0)
                    if deleted_count > 0:
                        await DB.execute(
                            "DELETE FROM posts "
                            "WHERE channel_db_id = ? AND published = 0",
                            (ch_db_id,))
                        logger.info(
                            "🗑️ Forbidden: حذف %d منشور من قناة #%d "
                            "(البوت مطرود — لن تُنشر أبداً)",
                            deleted_count, ch_db_id)
                except Exception as _del_e:
                    logger.warning(
                        "حذف منشورات قناة #%d فشل: %s", ch_db_id, _del_e)
            circuit.record_permanent_failure()
            _metrics_inc('publishes_forbidden')
            _metrics_inc('publishes_failed')
            try:
                _task = asyncio.create_task(
                    _notify_channel_owner_kicked(
                        context, ch_db_id, deleted_count=deleted_count))
                ACTIVE_TASKS.add(_task)
                _task.add_done_callback(ACTIVE_TASKS.discard)
            except Exception:
                pass
            return (
                "db_pending"
                if delivery_confirmed or not ban_confirmed
                else False
            )
        except Exception as e:
            logger.critical(
                "PUBLISH-DELIVERY-AMBIGUOUS manual post=%s channel=%s "
                "error=%s: %s; claim retained, automatic retry blocked",
                post_id, ch_db_id, type(e).__name__, e, exc_info=True)
            circuit.release_half_open()
            return "db_pending"

    @staticmethod
    async def _publish_all(context, bot, user_id, channels):
        lang = 'ar'
        try: lang = await DB.get_user_language(user_id) or 'ar'
        except Exception: pass
        published = 0; failed = 0; db_pending = 0; tasks = []
        banned_count = 0; no_post_count = 0; lost_count = 0
        published_ch_ids: List[int] = []
        pending_batch_tasks: List[asyncio.Task] = []
        try:
            for ch in channels:
                chd = _row_to_dict(ch) or {}
                if _is_banned(chd):
                    banned_count += 1; continue
                raw_result = await DB.get_next_post(chd.get('id'))
                post, _ = CallbackHandlers._unwrap_get_next_post(
                    raw_result)
                if post and isinstance(post, dict):
                    ch_info = await DB.get_channel_info(
                        user_id, chd.get('id'))
                    ch_info_d = _row_to_dict(ch_info)
                    if ch_info_d and ch_info_d.get('channel_id'):
                        tasks.append((chd.get('id'),
                                      ch_info_d['channel_id'], post))
                    else:
                        pid = post.get('id')
                        if pid:
                            try: await DB.increment_post_fail(pid)
                            except Exception: pass
                        lost_count += 1
                else: no_post_count += 1
            if not tasks:
                if banned_count == len(channels):
                    msg = await _trans(
                        'all_channels_banned', lang, "❌")
                elif no_post_count == len(channels) - banned_count:
                    msg = await _trans(
                        'no_valid_posts_short', lang, "📭")
                else:
                    msg = await _trans('no_valid_posts', lang, "📭")
                await safe_send(bot, user_id, msg); return

            async def run(task):
                async with _publish_semaphore:
                    try:
                        await asyncio.wait_for(
                            PUBLISH_RATE_LIMITER.acquire(),
                            timeout=PUBLISH_ACQUIRE_TIMEOUT)
                    except asyncio.TimeoutError: return False
                    except Exception: pass
                    result = await CallbackHandlers._publish_single(
                        context, bot, task[0], task[1], task[2])
                try:
                    await asyncio.sleep(
                        CallbackHandlers.PUBLISH_DELAY_SECONDS)
                except Exception: pass
                return result

            BATCH = CallbackHandlers.PUBLISH_BATCH_SIZE
            for i in range(0, len(tasks), BATCH):
                batch = tasks[i:i + BATCH]
                batch_tasks: List[asyncio.Task] = [
                    asyncio.create_task(run(t)) for t in batch]
                pending_batch_tasks.extend(batch_tasks)
                try:
                    results = await asyncio.gather(
                        *batch_tasks, return_exceptions=True)
                except asyncio.CancelledError:
                    for bt in list(pending_batch_tasks):
                        if not bt.done(): bt.cancel()
                    try:
                        await asyncio.gather(
                            *pending_batch_tasks,
                            return_exceptions=True)
                    except Exception: pass
                    pending_batch_tasks.clear(); raise
                finally:
                    for bt in batch_tasks:
                        try: pending_batch_tasks.remove(bt)
                        except ValueError: pass
                for (ch_db_id, _ch_tele, _post), r in zip(batch, results):
                    if r is True:
                        published += 1
                        published_ch_ids.append(ch_db_id)
                    elif r == "db_pending":
                        db_pending += 1
                    else:
                        failed += 1
            if lost_count:
                summary = _fmt(await _trans(
                    'publish_summary_lost', lang,
                    "✅ {published} ❌ {failed} ⚠️ {lost}"),
                    published=published, failed=failed, lost=lost_count)
            else:
                summary = _fmt(await _trans(
                    'publish_summary', lang, "✅ {published} ❌ {failed}"),
                    published=published, failed=failed)
            if db_pending:
                summary += (
                    f"\n⚠️ {db_pending} منشور أُرسل إلى تيليجرام "
                    "لكن لم يتأكد حفظ حالته في قاعدة البيانات. "
                    "تحقق قبل إعادة نشره.")
            await safe_send(bot, user_id, summary)
            try: await invalidate_user_cache(user_id)
            except Exception: pass
            for cid in published_ch_ids:
                try: await posts_cache.invalidate(cid)
                except Exception: pass
                await _invalidate_post_count_cache(cid)
        except asyncio.CancelledError:
            for bt in list(pending_batch_tasks):
                if not bt.done(): bt.cancel()
            try:
                await asyncio.gather(*pending_batch_tasks,
                                     return_exceptions=True)
            except Exception: pass
            raise
        except Exception as e:
            logger.error(f"❌ _publish_all: {e}", exc_info=True)
            try:
                msg = _fmt(await _trans(
                    'publish_all_failed', lang, "❌"),
                    error=str(e)[:100])
                await safe_send(bot, user_id, msg)
            except Exception: pass

    @staticmethod
    def _get_handlers_analytics_module():
        try:
            return importlib.import_module("handlers_analytics")
        except ImportError:
            try:
                return importlib.import_module(
                    ".handlers_analytics", package=__package__)
            except (ImportError, TypeError, ValueError):
                return None

    @staticmethod
    async def _show_analytics_menu(update, context, query, user_id, lang):
        _ha = CallbackHandlers._get_handlers_analytics_module()
        if _ha is None:
            logger.error(
                "❌ FIX-C7.b: handlers_analytics غير متاح")
            try:
                await safe_edit(query,
                    await _trans('not_available', lang, "⚠️"),
                    bot=context.bot)
            except Exception: pass
            return
        fn = None
        for _name in ('show_analytics_menu', 'show_menu',
                      'render_analytics_menu', 'analytics_menu'):
            _cand = getattr(_ha, _name, None)
            if callable(_cand):
                fn = _cand; break
        if fn is None:
            logger.error(
                "❌ handlers_analytics لا يوفّر show_analytics_menu")
            try:
                await safe_edit(query,
                    await _trans('not_available', lang, "⚠️"),
                    bot=context.bot)
            except Exception: pass
            return
        try:
            sig = inspect.signature(fn)
            nparams = len(sig.parameters)
            if nparams >= 5:
                await fn(update, context, query, user_id, lang)
            elif nparams >= 4:
                await fn(query, context, user_id, lang)
            elif nparams >= 3:
                await fn(query, context, user_id)
            else:
                await fn(query, context)
        except Exception as e:
            logger.error(f"❌ _show_analytics_menu: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    @staticmethod
    async def _handle_analytics(update, context, query, user_id,
                                 lang, data):
        _ha = CallbackHandlers._get_handlers_analytics_module()
        if _ha is None:
            logger.error(
                "❌ FIX-C7.b: handlers_analytics غير متاح")
            try:
                await safe_edit(query,
                    await _trans('not_available', lang, "⚠️"),
                    bot=context.bot)
            except Exception: pass
            return
        fn = None
        for _name in ('handle_analytics_callback', 'handle_analytics',
                      'analytics_callback', 'handle_callback'):
            _cand = getattr(_ha, _name, None)
            if callable(_cand):
                fn = _cand; break
        if fn is None:
            logger.error(
                "❌ handlers_analytics لا يوفّر handle_analytics_callback")
            try:
                await safe_edit(query,
                    await _trans('not_available', lang, "⚠️"),
                    bot=context.bot)
            except Exception: pass
            return
        try:
            sig = inspect.signature(fn)
            nparams = len(sig.parameters)
            if nparams >= 6:
                await fn(update, context, query, user_id, lang, data)
            elif nparams >= 5:
                await fn(update, context, query, user_id, data)
            elif nparams >= 4:
                await fn(query, context, user_id, data)
            elif nparams >= 3:
                await fn(query, context, user_id)
            else:
                await fn(update, context)
        except Exception as e:
            logger.error(f"❌ _handle_analytics: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    @staticmethod
    async def _show_post_list(update, context, query, user_id, lang=None):
        if not lang: lang = await DB.get_user_language(user_id) or 'ar'
        active = await DB.get_active_channel(user_id)
        if not active:
            await safe_edit(query,
                await _trans('no_active_channel', lang, "❌"),
                bot=context.bot); return
        per_page = 5
        cache_key = f"post_count_{active}"
        try: total = await _post_count_cache.get(cache_key)
        except Exception: total = None
        if total is None:
            total = await DB.fetchval(
                "SELECT COUNT(*) FROM posts WHERE channel_db_id=?",
                (active,), default=0)
            try:
                await _post_count_cache.set(
                    cache_key, total, ttl=POST_COUNT_CACHE_TTL)
            except Exception: pass
        if not isinstance(total, int):
            try: total = int(total)
            except (TypeError, ValueError): total = 0
        if total < 0: total = 0
        total_pages = max(1, (total + per_page - 1) // per_page)
        page = _coerce_int(context.user_data.get('post_page'), 0)
        if page >= total_pages: page = total_pages - 1
        if page < 0: page = 0
        context.user_data['post_page'] = page
        posts = await DB.fetchall(
            "SELECT id, text, published FROM posts "
            "WHERE channel_db_id=? "
            "ORDER BY created_at ASC LIMIT ? OFFSET ?",
            (active, per_page, page * per_page))
        title = await _trans('post_list', lang, "📋")
        text = f"{title} ({page + 1}/{total_pages})\n\n"
        kb = []
        for p in posts:
            pd = _row_to_dict(p) or {}
            pid = pd.get('id')
            if pid is None: continue
            raw_preview = str(pd.get('text') or '')
            preview = _html.escape(
                raw_preview.translate(_CONTROL_CHARS_MAP)[:30])
            is_claimed = _coerce_int(pd.get('published'), 0) == 2
            if is_claimed:
                text += f"⏳ {pid}: {preview} — قيد الإرسال/نتيجة غير محسومة\n"
            else:
                text += f"🆔 {pid}: {preview}\n"
                kb.append([InlineKeyboardButton(f"🗑️ {pid}",
                    callback_data=f"post_del_confirm:{pid}")])
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                await _trans('prev_btn', lang, "⬅️"),
                callback_data="post_page_prev"))
        if page < total_pages - 1:
            nav.append(InlineKeyboardButton(
                await _trans('next_btn', lang, "Next ➡️"),
                callback_data="post_page_next"))
        if nav: kb.append(nav)
        kb.append([InlineKeyboardButton(
            await _trans('post_rec', lang, "♻️"),
            callback_data=CB.POST_REC)])
        kb.append([InlineKeyboardButton(
            await _trans('post_clear', lang, "🧹"),
            callback_data=f"{CB.POST_CLEAR}_confirm")])
        kb.append([InlineKeyboardButton(
            KeyboardFactory.get_text("back", lang),
            callback_data=CB.BACK)])
        display_text = (text if posts
                        else await _trans('no_posts', lang, "📭"))
        await safe_edit(query, display_text,
            reply_markup=InlineKeyboardMarkup(kb),
            bot=context.bot)

    @staticmethod
    async def _show_admin_channels(update, context, query, user_id, lang):
        try:
            page = _coerce_int(context.user_data.get('adm_ch_page'), 0)
            if page < 0: page = 0
            per_page = ADMIN_PAGE_SIZE
            total_row = await DB.fetchone(
                "SELECT COUNT(*) AS cnt FROM user_channels")
            total = _coerce_int(
                (_row_to_dict(total_row) or {}).get('cnt'), 0)
            total_pages = max(1, (total + per_page - 1) // per_page)
            if page >= total_pages: page = total_pages - 1
            context.user_data['adm_ch_page'] = page
            offset = page * per_page
            rows = await DB.fetchall(
                "SELECT id, channel_id, channel_name, user_id, banned "
                "FROM user_channels ORDER BY id DESC LIMIT ? OFFSET ?",
                (per_page, offset))
            title = await _trans('admin_channels_title', lang,
                                 "📡 إدارة القنوات")
            text = (f"{title} — ({page + 1}/{total_pages})\n"
                    f"📊 إجمالي: {total}\n\n")
            kb = [[InlineKeyboardButton(
                "⚠️ تسوية النشر المعلّق",
                callback_data="admin_publish_claims")]]
            for r in rows:
                rd = _row_to_dict(r) or {}
                ch_id = rd.get('id')
                if ch_id is None: continue
                banned = _is_banned(rd)
                status = "🚫" if banned else "✅"
                name = _safe_display_name(rd.get('channel_name'), '?', 25)
                owner = rd.get('user_id')
                text += (f"{status} <b>{name}</b> — "
                         f"<code>{owner}</code>\n")
                toggle_lbl = "🔓 تفعيل" if banned else "🚫 حظر"
                kb.append([InlineKeyboardButton(
                    f"{toggle_lbl} ({name})",
                    callback_data=f"admin_toggle_ch:{ch_id}")])
            nav = []
            if page > 0:
                nav.append(InlineKeyboardButton(
                    "⬅️", callback_data=f"adm_ch_page:{page - 1}"))
            if page < total_pages - 1:
                nav.append(InlineKeyboardButton(
                    "➡️", callback_data=f"adm_ch_page:{page + 1}"))
            if nav: kb.append(nav)
            kb.append([InlineKeyboardButton(
                KeyboardFactory.get_text("back", lang),
                callback_data=CB.ADMIN)])
            await safe_edit(query, text,
                reply_markup=InlineKeyboardMarkup(kb),
                parse_mode='HTML', bot=context.bot)
        except Exception as e:
            logger.error(f"_show_admin_channels: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    @staticmethod
    async def _show_admin_groups(update, context, query, user_id, lang):
        try:
            page = _coerce_int(context.user_data.get('adm_gr_page'), 0)
            if page < 0: page = 0
            per_page = ADMIN_PAGE_SIZE
            total_row = await DB.fetchone(
                "SELECT COUNT(*) AS cnt FROM bot_groups")
            total = _coerce_int(
                (_row_to_dict(total_row) or {}).get('cnt'), 0)
            total_pages = max(1, (total + per_page - 1) // per_page)
            if page >= total_pages: page = total_pages - 1
            context.user_data['adm_gr_page'] = page
            offset = page * per_page
            rows = await DB.fetchall(
                "SELECT chat_id, chat_name, banned FROM bot_groups "
                "ORDER BY chat_id DESC LIMIT ? OFFSET ?",
                (per_page, offset))
            title = await _trans('admin_groups_title', lang,
                                 "👥 إدارة المجموعات")
            text = (f"{title} — ({page + 1}/{total_pages})\n"
                    f"📊 إجمالي: {total}\n\n")
            kb = []
            for r in rows:
                rd = _row_to_dict(r) or {}
                chat_id = rd.get('chat_id')
                if chat_id is None: continue
                banned = _is_banned(rd)
                status = "🚫" if banned else "✅"
                name = _safe_display_name(
                    rd.get('chat_name'), f"Group {chat_id}", 25)
                text += (f"{status} <b>{name}</b> — "
                         f"<code>{chat_id}</code>\n")
                toggle_lbl = "🔓 فك الحظر" if banned else "🚫 حظر"
                kb.append([InlineKeyboardButton(
                    f"{toggle_lbl} ({name})",
                    callback_data=f"admin_toggle_gr:{chat_id}")])
            nav = []
            if page > 0:
                nav.append(InlineKeyboardButton(
                    "⬅️", callback_data=f"adm_gr_page:{page - 1}"))
            if page < total_pages - 1:
                nav.append(InlineKeyboardButton(
                    "➡️", callback_data=f"adm_gr_page:{page + 1}"))
            if nav: kb.append(nav)
            kb.append([InlineKeyboardButton(
                KeyboardFactory.get_text("back", lang),
                callback_data=CB.ADMIN)])
            await safe_edit(query, text,
                reply_markup=InlineKeyboardMarkup(kb),
                parse_mode='HTML', bot=context.bot)
        except Exception as e:
            logger.error(f"_show_admin_groups: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    # 🆕 v9.7.31: لوحة المقاييس الحية — 3 طبقات (DB + bot.py + CB)
    @staticmethod
    async def _show_metrics_dashboard(query, context, user_id, lang):
        try:
            snap = _metrics_snapshot()
            lat = snap.get('callbacks_latency', {})
            top = snap.get('top_callbacks', {})
            top_sorted = sorted(top.items(), key=lambda kv: -kv[1])[:5]
            top_lines = "\n".join(
                f"   • <code>{_html.escape(k)}</code>: {v}"
                for k, v in top_sorted) or "   —"

            bm = _read_bot_metrics()
            bot_available = bool(bm)
            bot_posts_success = int(bm.get("posts_success") or 0)
            bot_posts_failed = int(bm.get("posts_failed") or 0)
            bot_pings_total = int(bm.get("pings_total") or 0)
            bot_pings_sum = int(bm.get("ping_sum_ms") or 0)
            bot_pings_avg = (
                (bot_pings_sum // bot_pings_total)
                if bot_pings_total else 0
            )
            bot_ping_min = bm.get("ping_min_ms")
            bot_ping_max = bm.get("ping_max_ms")

            db_posts_24h = await _read_posts_count_from_db(hours=24)
            db_posts_1h = await _read_posts_count_from_db(hours=1)
            db_24h_str = (
                "—" if db_posts_24h is None else str(db_posts_24h))
            db_1h_str = (
                "—" if db_posts_1h is None else str(db_posts_1h))

            bot_avail_str = "✅" if bot_available else "❌"

            text = (
                "📊 <b>لوحة المقاييس الحية</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                f"⏱️ التحديث: "
                f"<code>{_html.escape(TimeUtils.mecca_iso())}</code>\n"
                f"🕐 مدة التشغيل: {snap.get('uptime_seconds', 0)}s\n\n"
                f"📞 إجمالي Callbacks: "
                f"<b>{snap.get('callbacks_total', 0)}</b>\n"
                f"❌ فشل: <b>{snap.get('callbacks_failed', 0)}</b>\n"
                "⚠️ Rate-limited: "
                f"<b>{snap.get('callbacks_rate_limited', 0)}</b>\n\n"
                "⏱️ <b>زمن الاستجابة:</b>\n"
                f"   🟢 &lt;100ms: {lat.get('<100ms', 0)}\n"
                f"   🟡 100ms-1s: {lat.get('100ms-1s', 0)}\n"
                f"   🔴 &gt;1s: {lat.get('>1s', 0)}\n\n"
                f"🔝 <b>Top callbacks:</b>\n{top_lines}\n\n"
                "📤 <b>النشر:</b>\n"
                f"   🗄️ <b>DB (آخر 24h):</b> <b>{db_24h_str}</b>\n"
                f"   🗄️ <b>DB (آخر 1h):</b> <b>{db_1h_str}</b>\n"
                f"   ⚡ bot.py {bot_avail_str} — success: "
                f"<b>{bot_posts_success}</b> | failed: "
                f"<b>{bot_posts_failed}</b>\n"
                f"   📋 CB metrics (since restart): "
                f"success=<b>{snap.get('publishes_success', 0)}</b> | "
                f"failed=<b>{snap.get('publishes_failed', 0)}</b>\n"
                f"   ⛔ Forbidden: "
                f"<b>{snap.get('publishes_forbidden', 0)}</b>\n"
                "   ⚠️ Rate-limited: "
                f"<b>{snap.get('publishes_rate_limited', 0)}</b>\n\n"
                "🏓 <b>Ping (bot.py):</b>\n"
                f"   📊 count: <b>{bot_pings_total}</b>\n"
            )

            if bot_pings_total > 0:
                text += (
                    f"   ⚡ avg: <b>{bot_pings_avg}ms</b>\n"
                    f"   🟢 min: <b>{bot_ping_min}ms</b>\n"
                    f"   🔴 max: <b>{bot_ping_max}ms</b>\n\n"
                )
            else:
                text += (
                    "   <i>لم يُسجَّل ping بعد — استخدم /ping</i>\n\n"
                )

            text += (
                f"⚡ دوائر فتحت: "
                f"<b>{snap.get('circuit_opened', 0)}</b>\n"
                f"🚫 دوائر حجبت: "
                f"<b>{snap.get('circuit_blocked', 0)}</b>\n"
                f"🔌 دوائر حالية: <b>{len(_publish_circuits)}</b>\n"
                f"📦 مهام نشطة: <b>{len(ACTIVE_TASKS)}</b>\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "💡 <i>أرقام DB هي المصدر الموثوق. "
                "bot.py in-memory تُصفَّر عند النشر. "
                "استخدم /posts_stats لعرض DB مفصّل لكل قناة.</i>"
            )

            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 تحديث",
                    callback_data="admin_metrics_live")],
                [InlineKeyboardButton("🗑️ تصفير العدّادات",
                    callback_data="admin_metrics_reset")],
                [InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.ADMIN)]])
            await safe_edit(query, text, reply_markup=kb,
                parse_mode='HTML', bot=context.bot)
        except Exception as e:
            logger.error(
                f"_show_metrics_dashboard: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    @staticmethod
    async def _show_admin_update_channel_menu(query, context, user_id, lang):
        try:
            try: ch = await DB.get_updates_channel()
            except Exception: ch = None
            report = await _check_updates_channel_health(context.bot, ch)
            status = report.get('status', 'error')
            if status == 'ok':
                header = "✅ <b>قناة التحديثات سليمة</b>"
            elif status == 'empty':
                header = "📭 <b>لا توجد قناة تحديثات</b>"
            elif status == 'warn':
                header = "⚠️ <b>قناة التحديثات تحتاج إجراء</b>"
            else:
                header = "🔴 <b>خطأ في قناة التحديثات</b>"
            lines = [header, "━━━━━━━━━━━━━━━━━━━━━━", ""]
            if ch:
                lines.append(
                    f"📢 القناة: <code>{_html.escape(str(ch))}</code>")
            else:
                lines.append("📢 القناة: —")
            if report.get('title'):
                lines.append(
                    f"📝 العنوان: "
                    f"{_html.escape(str(report['title']))}")
            if report.get('url'):
                lines.append(
                    f"🔗 الرابط: "
                    f"{_html.escape(str(report['url']))}")
            lines.append(
                f"🛡️ البوت مشرف: "
                f"{'✅' if report.get('bot_is_admin') else '❌'}")
            lines.append(
                f"✉️ صلاحية الدعوة: "
                f"{'✅' if report.get('bot_can_invite') else '❌'}")
            text = "\n".join(lines)
            warn = _build_updates_channel_health_warning(report, lang)
            if warn:
                text += "\n\n" + warn
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    await _trans('set_updates_channel_btn', lang,
                                 "🔗 تعيين القناة"),
                    callback_data="admin_change_update_ch")],
                [InlineKeyboardButton(
                    await _trans('recheck_btn', lang, "🔍 إعادة فحص"),
                    callback_data="admin_recheck_update_ch")],
                [InlineKeyboardButton(
                    await _trans('remove_update_channel_btn', lang,
                                 "🗑️ إزالة"),
                    callback_data="admin_remove_update_ch")],
                [InlineKeyboardButton(
                    await _trans('send_update_btn', lang,
                                 "📝 إرسال تحديث"),
                    callback_data="admin_send_update")],
                [InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.ADMIN)]])
            await safe_edit(query, text, reply_markup=kb,
                parse_mode='HTML', bot=context.bot)
        except Exception as e:
            logger.error(
                f"_show_admin_update_channel_menu: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    @staticmethod
    async def _do_backup(context, user_id, lang):
        try:
            PATHS.BACKUPS.mkdir(parents=True, exist_ok=True)
            backup_file = (PATHS.BACKUPS /
                f"backup_"
                f"{TimeUtils.utc_now().strftime('%Y%m%d_%H%M%S')}.db")
            success = False
            if hasattr(DB, "backup_database"):
                try:
                    result = await asyncio.wait_for(
                        DB.backup_database(backup_file),
                        timeout=_BACKUP_TIMEOUT_SECONDS)
                    success = bool(result)
                except asyncio.TimeoutError:
                    logger.error(
                        "❌ DB.backup_database timeout بعد %.0fs",
                        _BACKUP_TIMEOUT_SECONDS)
                    success = False
                except Exception as e:
                    logger.warning(f"DB.backup_database: {e}")
                    success = False
            if (not success
                    and getattr(DB, "DB_TYPE", "sqlite") == "sqlite"):
                try:
                    def _backup():
                        import sqlite3 as sqlite3_sync
                        src = sqlite3_sync.connect(str(PATHS.DB))
                        dst = sqlite3_sync.connect(str(backup_file))
                        with dst: src.backup(dst)
                        dst.close(); src.close()
                    await asyncio.to_thread(_backup)
                    success = True
                except Exception as e:
                    logger.error(f"SQLite backup: {e}")
                    success = False
            if success:
                try:
                    await DB.set_setting(
                        'last_backup', TimeUtils.sql_iso())
                except Exception: pass
                try:
                    def _cleanup_old_backups() -> int:
                        backups = sorted(
                            PATHS.BACKUPS.glob("backup_*"),
                            key=lambda x: x.stat().st_mtime,
                            reverse=True)
                        removed = 0
                        for old in backups[MAX_BACKUPS:]:
                            try:
                                old.unlink()
                                removed += 1
                            except Exception:
                                pass
                        return removed
                    _removed = await asyncio.to_thread(
                        _cleanup_old_backups)
                    if _removed:
                        logger.debug(
                            "🧹 cleanup old backups: %d محذوف",
                            _removed)
                except Exception as _ce:
                    logger.debug("cleanup old backups: %s", _ce)
                # Prefer the gzip artifact produced by backup_database(compress=True).
                # Keep the raw file as a compatibility fallback for older backends.
                compressed_file = backup_file.with_suffix(
                    backup_file.suffix + ".gz")
                upload_file = backup_file
                if (compressed_file.is_file()
                        and compressed_file.stat().st_size > 0):
                    gzip_valid = await asyncio.to_thread(
                        _is_valid_gzip_backup, compressed_file)
                    if gzip_valid:
                        upload_file = compressed_file
                    else:
                        logger.error(
                            "BACKUP-UPLOAD-GZIP-INVALID file=%s; "
                            "falling back to raw backup",
                            compressed_file.name)
                if (not upload_file.is_file()
                        or upload_file.stat().st_size <= 0):
                    logger.error(
                        "BACKUP-UPLOAD-NO-VALID-ARTIFACT raw=%s compressed=%s",
                        backup_file.name, compressed_file.name)
                    await safe_send(
                        context.bot, user_id,
                        "⚠️ تم إنشاء النسخة لكن تعذر التحقق من ملف الإرسال.")
                    return
                text = _fmt(await _trans(
                    'backup_success_full', lang,
                    "✅ <b>تم إنشاء نسخة احتياطية</b>\n"
                    "📁 <code>{name}</code>"),
                    name=upload_file.name)
                send_ok = False
                upload_started = time.monotonic()
                upload_size = upload_file.stat().st_size
                logger.info(
                    "BACKUP-UPLOAD-START file=%s size_bytes=%d compressed=%s",
                    upload_file.name, upload_size,
                    upload_file.suffix == ".gz")
                try:
                    with open(upload_file, 'rb') as f:
                        await context.bot.send_document(
                            chat_id=user_id, document=f,
                            filename=upload_file.name,
                            # Override the shared 20s write timeout for this
                            # large upload only; leave global request pools intact.
                            read_timeout=90.0,
                            write_timeout=120.0,
                            connect_timeout=30.0,
                            pool_timeout=20.0)
                    send_ok = True
                    logger.info(
                        "BACKUP-UPLOAD-SUCCESS file=%s size_bytes=%d "
                        "elapsed=%.2fs",
                        upload_file.name, upload_size,
                        time.monotonic() - upload_started)
                except Exception as _se:
                    err_msg = str(_se)[:120]
                    logger.warning(
                        "BACKUP-UPLOAD-FAILED file=%s size_bytes=%d "
                        "elapsed=%.2fs error_type=%s error=%s",
                        upload_file.name, upload_size,
                        time.monotonic() - upload_started,
                        type(_se).__name__, err_msg)
                    try:
                        await safe_send(context.bot, user_id,
                            _fmt(await _trans(
                                'backup_send_failed', lang,
                                "⚠️ النسخة أُنشئت لكن فشل إرسالها:\n"
                                "<code>{err}</code>"),
                                err=_html.escape(err_msg)),
                            parse_mode='HTML')
                    except Exception: pass
                if send_ok:
                    await safe_send(context.bot, user_id, text,
                                     parse_mode='HTML')
            else:
                await safe_send(context.bot, user_id,
                    await _trans('backup_failed', lang, "❌"))
        except Exception as e:
            logger.error(f"_do_backup: {e}", exc_info=True)
            try:
                await safe_send(context.bot, user_id,
                    f"❌ {str(e)[:100]}")
            except Exception: pass

    @staticmethod
    async def _do_pg_restore(context, user_id, lang, backup_file):
        '''
        🆕 v9.7.33-PG-RESTORE — استعادة نسخة على PostgreSQL من البوت.

        المسارات (تُكتشف تلقائياً في pg_restore_fix):
          - SQLite .db → استعادة data-only داخل معاملة واحدة
            (TRUNCATE + نسخ + إصلاح sequences + تحقق أعداد الصفوف).
          - pg_dump نصي / مضغوط (.dump/.sql/.gz) → psql -f.
          - pg_dump بصيغة custom (PGDMP) → pg_restore.
        الترتيب: نسخة أمان إلزامية → إغلاق اتصالات البوت →
        الاستعادة → إعادة الاتصال (إياً كانت النتيجة) → التقرير.
        '''
        if _PG_RESTORE_LOCK.locked():
            try:
                await safe_send(context.bot, user_id,
                    await _trans('restore_pg_busy', lang,
                        "⚠️ استعادة أخرى قيد التنفيذ — انتظر انتهاءها."))
            except Exception: pass
            return
        async with _PG_RESTORE_LOCK:
            db_closed = False
            result = {'ok': False, 'error': 'لم تبدأ الاستعادة'}
            try:
                # 0) نسخة أمان إلزامية قبل أي استعادة مدمّرة.
                # لا نتابع إذا تعذر إنشاؤها أو التحقق من نجاحها.
                try:
                    _pre = (PATHS.BACKUPS /
                        f"pre_restore_"
                        f"{TimeUtils.mecca_now().strftime('%Y%m%d_%H%M%S_%f')}.dump")
                    _backup_ok = await DB.backup_database(
                        _pre, compress=True)
                except Exception as _be:
                    logger.error(
                        "❌ تعذر إنشاء نسخة أمان قبل الاستعادة: %s",
                        type(_be).__name__)
                    _backup_ok = False
                if not _backup_ok:
                    result = {
                        'ok': False,
                        'error': 'أُلغيت الاستعادة: تعذر إنشاء نسخة أمان قبل التنفيذ.',
                    }
                    await safe_send(
                        context.bot, user_id,
                        "❌ أُلغيت الاستعادة؛ لم يتم تغيير قاعدة البيانات "
                        "لأن إنشاء نسخة الأمان السابقة للاستعادة فشل.")
                    return
                logger.info(
                    "🛡️ نسخة أمان قبل الاستعادة: %s", _pre.name)

                # 1) إغلاق اتصالات البوت شرط أساسي قبل تشغيل أداة الاستعادة.
                close_fn = getattr(DB, 'close', None)
                if not callable(close_fn):
                    result = {
                        'ok': False,
                        'error': 'أُلغيت الاستعادة: لا تتوفر دالة إغلاق اتصالات قاعدة البيانات.',
                    }
                    await safe_send(
                        context.bot, user_id,
                        "❌ أُلغيت الاستعادة؛ تعذر التأكد من إغلاق "
                        "اتصالات قاعدة البيانات.")
                    return
                try:
                    db_closed = True  # ensure finally attempts reconnect on close failure
                    await close_fn(raise_on_error=True)
                except Exception as _close_error:
                    logger.error(
                        "❌ تعذر إغلاق اتصالات قاعدة البيانات قبل الاستعادة: %s",
                        type(_close_error).__name__)
                    result = {
                        'ok': False,
                        'error': 'أُلغيت الاستعادة: فشل إغلاق اتصالات قاعدة البيانات.',
                    }
                    await safe_send(
                        context.bot, user_id,
                        "❌ أُلغيت الاستعادة؛ لم يتم تشغيلها لأن إغلاق "
                        "اتصالات قاعدة البيانات فشل.")
                    return
                # 2) تنفيذ الاستعادة نفسها
                try:
                    try:
                        from .pg_restore_fix import (
                            restore_backup_to_postgres)
                    except ImportError:
                        from handlers.pg_restore_fix import (
                            restore_backup_to_postgres)
                    result = await asyncio.wait_for(
                        restore_backup_to_postgres(backup_file),
                        timeout=_PG_RESTORE_TIMEOUT_SECONDS)
                except asyncio.TimeoutError:
                    logger.error("❌ مهلة الاستعادة على PostgreSQL")
                    result = {
                        'ok': False,
                        'error': (f"انتهت المهلة "
                                  f"({_PG_RESTORE_TIMEOUT_SECONDS:.0f}s)"),
                    }
                except Exception as e:
                    logger.error(f"❌ restore_backup_to_postgres: {e}",
                                 exc_info=True)
                    result = {'ok': False, 'error': str(e)}
            finally:
                # 3) إعادة توصيل قاعدة البيانات — إياً كانت النتيجة
                if db_closed:
                    reconnected = False
                    try:
                        reconnect_fn = getattr(DB, 'reconnect', None)
                        if callable(reconnect_fn):
                            if await reconnect_fn():
                                reconnected = True
                        if not reconnected:
                            for _name in ('initialize_db', 'initialize',
                                          'pre_initialize'):
                                _fn = getattr(DB, _name, None)
                                if callable(_fn):
                                    await _fn()
                                    reconnected = True
                                    break
                    except Exception as e:
                        logger.error(
                            f"❌ DB reconnect بعد الاستعادة: {e}",
                            exc_info=True)
                    if not reconnected:
                        logger.critical(
                            "🚨 DB مغلق بعد استعادة PostgreSQL!")
                        try:
                            await safe_send(context.bot, user_id,
                                "🚨 <b>خطأ حرج</b>\n\n"
                                "تمت محاولة الاستعادة لكن تعذّر إعادة "
                                "الاتصال.\nأعد تشغيل البوت يدوياً.",
                                parse_mode='HTML')
                        except Exception: pass
            # 4) التقرير النهائي للمستخدم
            try:
                if result.get('ok'):
                    _details = _html.escape(
                        str(result.get('detail') or '')[:1000])
                    text = _fmt(await _trans('restore_pg_success', lang,
                        "✅ <b>تمت الاستعادة على PostgreSQL</b>\n"
                        "{details}\n\nأعد تشغيل البوت."),
                        details=_details)
                else:
                    _err = _html.escape(
                        str(result.get('error', ''))[:200])
                    text = _fmt(await _trans('restore_pg_failed', lang,
                        "❌ <b>فشلت الاستعادة</b>\n<code>{err}</code>"),
                        err=_err)
                await safe_send(context.bot, user_id, text,
                                 parse_mode='HTML')
            except Exception as e:
                logger.error(f"_do_pg_restore report: {e}")

    @staticmethod
    async def _show_restore_backups(update, context, query, user_id, lang):
        try:
            PATHS.BACKUPS.mkdir(parents=True, exist_ok=True)

            def _collect_backups():
                try:
                    _seen_backups = set()
                    _items = []
                    for _pat in ("backup_*.db", "backup_*.db.gz", "backup_*.dump",
                                 "backup_*.dump.gz", "backup_*.sql",
                                 "backup_*.sql.gz"):
                        for _b in PATHS.BACKUPS.glob(_pat):
                            if _b.name not in _seen_backups:
                                _seen_backups.add(_b.name)
                                _items.append(_b)
                    items = sorted(_items,
                        key=lambda x: x.stat().st_mtime,
                        reverse=True)[:MAX_BACKUPS]
                except Exception:
                    return []
                result = []
                for b in items:
                    try:
                        st = b.stat()
                        dt_utc = datetime.fromtimestamp(
                            st.st_mtime, tz=timezone.utc)
                        mtime = TimeUtils.utc_to_mecca(
                            dt_utc).strftime('%Y-%m-%d %H:%M')
                        result.append({
                            'name': b.name,
                            'size_kb': st.st_size / 1024,
                            'mtime': mtime,
                        })
                    except Exception as _e:
                        logger.debug(f"backup stat: {_e}")
                        result.append({
                            'name': b.name,
                            'size_kb': 0,
                            'mtime': '?',
                        })
                return result

            backups_info = await asyncio.to_thread(_collect_backups)
            if not backups_info:
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('upload_backup_btn', lang,
                                     "📤 رفع"),
                        callback_data="admin_upload_backup")],
                    [InlineKeyboardButton(
                        KeyboardFactory.get_text("back", lang),
                        callback_data=CB.ADMIN)]])
                await safe_edit(query,
                    await _trans('no_backups', lang,
                                 "📭 لا توجد نسخ"),
                    reply_markup=kb, bot=context.bot); return
            title = await _trans('restore_backups_title', lang,
                                 "📦 النسخ الاحتياطية")
            text = f"{title}\n━━━━━━━━━━━━━━━━━━━━━━\n\n"
            kb = []
            for info in backups_info:
                text += (f"📁 <code>{_html.escape(info['name'])}</code>\n"
                         f"   📅 {info['mtime']} • "
                         f"💾 {info['size_kb']:.1f} KB\n\n")
                kb.append([InlineKeyboardButton(
                    f"♻️ استرجاع {info['name'][:30]}",
                    callback_data=f"admin_restore_file:{info['name']}")])
            kb.append([InlineKeyboardButton(
                await _trans('upload_backup_btn', lang, "📤 رفع نسخة"),
                callback_data="admin_upload_backup")])
            kb.append([InlineKeyboardButton(
                KeyboardFactory.get_text("back", lang),
                callback_data=CB.ADMIN)])
            await safe_edit(query, text,
                reply_markup=InlineKeyboardMarkup(kb),
                parse_mode='HTML', bot=context.bot)
        except Exception as e:
            logger.error(f"_show_restore_backups: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    @staticmethod
    async def _show_updates_channel(query, context, user_id, lang):
        try:
            try: ch = await DB.get_updates_channel()
            except Exception: ch = None
            report = await _check_updates_channel_health(context.bot, ch)
            if not ch:
                text = await _trans('updates_channel_empty', lang,
                    "📭 لا توجد قناة تحديثات معيّنة.")
                kb = InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        KeyboardFactory.get_text("back", lang),
                        callback_data=CB.BACK)]])
                await safe_edit(query, text, reply_markup=kb,
                    parse_mode='HTML', bot=context.bot); return
            clean, url, is_username = _extract_updates_channel_link(ch)
            status_icon = {'ok': '🟢', 'warn': '🟡',
                           'error': '🔴', 'empty': '⚪'}.get(
                           report.get('status', 'error'), '⚪')
            text = (
                f"📢 <b>قناة التحديثات</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"{status_icon} الحالة: "
                f"<b>{_html.escape(report.get('status', '?'))}</b>\n"
                f"📎 المعرّف: "
                f"<code>{_html.escape(clean or '?')}</code>\n")
            if report.get('title'):
                text += (f"📝 العنوان: "
                         f"{_html.escape(str(report['title']))}\n")
            if url:
                text += f"🔗 الرابط: {_html.escape(url)}\n"
            warn = _build_updates_channel_health_warning(report, lang)
            if warn:
                text += "\n\n" + warn
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.BACK)]])
            await safe_edit(query, text, reply_markup=kb,
                parse_mode='HTML', bot=context.bot)
        except Exception as e:
            logger.error(f"_show_updates_channel: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    @staticmethod
    async def _handle_auto_reply(update, context, query, user_id, lang):
        data = (query.data or "")
        try:
            chat_id = _coerce_int(
                context.user_data.get('auto_chat'), 0)
            if not chat_id and ':' in data:
                parts = data.split(':', 1)
                if len(parts) == 2:
                    cid_str = parts[1].split(':', 1)[0]
                    try: chat_id = _coerce_int(cid_str)
                    except Exception: chat_id = 0
            if not chat_id:
                await safe_edit(query,
                    await _trans('invalid_data', lang, "❌"),
                    bot=context.bot); return
            if not await is_authorized_in_group(
                    context.bot, chat_id, user_id):
                context.user_data.pop('auto_chat', None)
                context.user_data.pop('reply_trigger_pending', None)
                await safe_edit(
                    query,
                    await _trans('no_permission', lang, "❌"),
                    bot=context.bot)
                return
            base = data.split(':', 1)[0] if ':' in data else data
            if base in ("auto_reply_menu", "auto_reply"):
                await _render_auto_reply_menu(
                    query, context, chat_id, lang)
                return
            if base == "auto_reply_toggle":
                settings = await DB.get_auto_reply_settings(
                    chat_id) or {}
                if not isinstance(settings, dict):
                    settings = _row_to_dict(settings) or {}
                new_val = (0 if _coerce_int(
                    settings.get('enabled'), 0) else 1)
                if hasattr(DB, 'set_auto_reply_enabled'):
                    await DB.set_auto_reply_enabled(
                        chat_id, bool(new_val))
                else:
                    await DB.update_auto_reply_settings(
                        chat_id, enabled=new_val)
                await _render_auto_reply_menu(
                    query, context, chat_id, lang)
                return
            if base == "auto_reply_admins":
                settings = await DB.get_auto_reply_settings(
                    chat_id) or {}
                if not isinstance(settings, dict):
                    settings = _row_to_dict(settings) or {}
                new_val = (0 if _coerce_int(
                    settings.get('only_admins'), 0) else 1)
                if hasattr(DB, 'set_auto_reply_only_admins'):
                    await DB.set_auto_reply_only_admins(
                        chat_id, bool(new_val))
                else:
                    await DB.update_auto_reply_settings(
                        chat_id, only_admins=new_val)
                await _render_auto_reply_menu(
                    query, context, chat_id, lang)
                return
            if base == "auto_reply_add":
                StateManager.set(user_id, UserState.WAIT_AUTO_KEY)
                context.user_data['auto_chat'] = chat_id
                await safe_edit(query,
                    await _trans('send_keyword_prompt', lang, "📝"),
                    bot=context.bot); return
            if base == "auto_reply_del":
                StateManager.set(user_id, UserState.WAIT_AUTO_DEL)
                context.user_data['auto_chat'] = chat_id
                await safe_edit(query,
                    await _trans('send_keyword_delete_prompt', lang,
                                 "🗑️"),
                    bot=context.bot); return
            if base == "auto_reply_list":
                try:
                    replies = await DB.fetchall(
                        "SELECT keyword, usage_count FROM auto_replies "
                        "WHERE chat_id=? AND is_active=1 LIMIT 50",
                        (chat_id,))
                except Exception: replies = []
                if replies:
                    lines = []
                    for r in replies:
                        rd = _row_to_dict(r) or {}
                        kw = _safe_str(rd.get('keyword'))
                        uc = _coerce_int(rd.get('usage_count'), 0)
                        lines.append(
                            f"• <code>{_html.escape(kw)}</code> ({uc}×)")
                    text = (await _trans(
                        'auto_replies_list_title', lang,
                        "📋 قائمة الردود") + "\n\n" + "\n".join(lines))
                else:
                    text = await _trans('no_replies', lang, "📭")
                back_lbl = KeyboardFactory.get_text("back", lang)
                kb = InlineKeyboardMarkup([[
                    InlineKeyboardButton(back_lbl,
                        callback_data=f"auto_reply_menu:{chat_id}")]])
                await safe_edit(query, text, reply_markup=kb,
                    parse_mode='HTML', bot=context.bot); return
            if base == "auto_reply_stats":
                try:
                    replies = await DB.fetchall(
                        "SELECT keyword, usage_count FROM auto_replies "
                        "WHERE chat_id=? ORDER BY usage_count DESC "
                        "LIMIT 10", (chat_id,))
                except Exception: replies = []
                total = sum(_coerce_int(
                    (_row_to_dict(r) or {}).get('usage_count'), 0)
                    for r in replies)
                text = (await _trans(
                    'auto_replies_stats_title', lang,
                    "📊 إحصائيات الردود") + f"\n\n∑ {total}\n")
                for r in replies:
                    rd = _row_to_dict(r) or {}
                    kw = _safe_str(rd.get('keyword'))
                    uc = _coerce_int(rd.get('usage_count'), 0)
                    text += f"• <code>{_html.escape(kw)}</code>: {uc}\n"
                back_lbl = KeyboardFactory.get_text("back", lang)
                kb = InlineKeyboardMarkup([[
                    InlineKeyboardButton(back_lbl,
                        callback_data=f"auto_reply_menu:{chat_id}")]])
                await safe_edit(query, text, reply_markup=kb,
                    parse_mode='HTML', bot=context.bot); return
            if base == "auto_reply_reset":
                try:
                    await DB.execute(
                        "DELETE FROM auto_replies WHERE chat_id=?",
                        (chat_id,))
                except Exception: pass
                await safe_send(context.bot, user_id,
                    await _trans('auto_replies_reset', lang, "🗑️"))
                await _render_auto_reply_menu(
                    query, context, chat_id, lang)
                return
            await safe_edit(query,
                await _trans('not_available', lang, "⚠️"),
                bot=context.bot)
        except Exception as e:
            logger.error(f"_handle_auto_reply: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    @staticmethod
    async def _handle_schedule(update, context, query, user_id, lang):
        data = (query.data or "")
        try:
            if data.startswith("sched_open:"):
                ch_id = _coerce_int(data.split(":")[-1])
                if ch_id <= 0:
                    await safe_edit(query,
                        await _trans('invalid_data', lang, "❌"),
                        bot=context.bot); return
                if not await _is_channel_owner(user_id, ch_id):
                    await safe_edit(query,
                        await _trans('not_owner', lang, "❌"),
                        bot=context.bot); return
                context.user_data['sched_ch'] = ch_id
                try:
                    kb = KeyboardFactory.build(
                        "channel_settings", lang=lang)
                except Exception:
                    kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                        KeyboardFactory.get_text("back", lang),
                        callback_data=CB.CH_LIST)]])
                await safe_edit(query,
                    await _trans('schedule_title', lang,
                                 "📅 اختر طريقة الجدولة:"),
                    reply_markup=kb, bot=context.bot); return
            base = data.split(':', 1)[0] if ':' in data else data
            ch_id = _coerce_int(
                context.user_data.get('sched_ch'), 0)
            if not ch_id:
                await safe_edit(query,
                    await _trans('no_active_channel', lang, "❌"),
                    bot=context.bot); return
            if not await _is_channel_owner(user_id, ch_id):
                await safe_edit(query,
                    await _trans('not_owner', lang, "❌"),
                    bot=context.bot)
                context.user_data.pop('sched_ch', None)
                return
            state_map = {
                "sched_min": UserState.WAIT_MIN,
                "sched_hour": UserState.WAIT_HOUR,
                "sched_day": UserState.WAIT_DAY,
                "sched_time": UserState.WAIT_PUB_TIME,
            }
            if base in state_map:
                StateManager.set(user_id, state_map[base])
                prompt_map = {
                    "sched_min": ('send_minutes_prompt',
                                  "⏱️ أرسل عدد الدقائق:"),
                    "sched_hour": ('send_hours_prompt',
                                   "🕐 أرسل عدد الساعات:"),
                    "sched_day": ('send_days_prompt',
                                  "📅 أرسل عدد الأيام:"),
                    "sched_time": ('send_time_prompt',
                                   "🕒 أرسل الوقت (HH:MM):"),
                }
                key, default = prompt_map[base]
                await safe_edit(query,
                    await _trans(key, lang, default),
                    bot=context.bot); return
            await safe_edit(query,
                await _trans('not_available', lang, "⚠️"),
                bot=context.bot)
        except Exception as e:
            logger.error(f"_handle_schedule: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    _ACT_TO_STATE = {
        "act_ban":      (UserState.WAIT_BAN,      "🚫 حظر"),
        "act_mute":     (UserState.WAIT_MUTE,     "🔇 كتم"),
        "act_warn":     (UserState.WAIT_WARN,     "⚠️ تحذير"),
        "act_kick":     (UserState.WAIT_KICK,     "👢 طرد"),
        "act_restrict": (UserState.WAIT_RESTRICT, "🔒 تقييد"),
        "act_unban":    (UserState.WAIT_UNBAN,    "🔓 فك حظر"),
        "act_pin":      (UserState.WAIT_PIN,      "📌 تثبيت"),
    }

    @staticmethod
    async def _handle_advanced_actions(update, context, query, user_id,
                                        lang):
        data = (query.data or "")
        try:
            base = data.split(':', 1)[0] if ':' in data else data
            is_global_legacy_action = (
                base.startswith("pen_")
                or base == "act_log"
                or (base.startswith("ban_") and ":" not in data)
            )
            if is_global_legacy_action and not CONFIG.is_developer(user_id):
                await safe_edit(
                    query,
                    await _trans('unauthorized', lang, "❌"),
                    bot=context.bot)
                return
            if base == "ban_add":
                StateManager.set(user_id, UserState.WAIT_KEYWORD)
                await safe_edit(query,
                    await _trans('send_keyword_prompt', lang, "📝"),
                    bot=context.bot); return
            if base == "ban_list":
                try: words = await DB.get_banned_words(-1) or []
                except Exception: words = []
                if words:
                    text = (await _trans(
                        'banned_words_title', lang,
                        "🚫 الكلمات المحظورة") + "\n\n"
                        + "\n".join(f"• {_html.escape(str(w))}"
                                    for w in words[:50]))
                else:
                    text = await _trans('no_data', lang, "📭")
                kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.SEC_CLOSE)]])
                await safe_edit(query, text, reply_markup=kb,
                    parse_mode='HTML', bot=context.bot); return
            if base == "ban_rem":
                StateManager.set(user_id, UserState.WAIT_REM_GLOBAL_BAN)
                await safe_edit(query,
                    await _trans('send_keyword_delete_prompt', lang,
                                 "🗑️"),
                    bot=context.bot); return
            if base in CallbackHandlers._ACT_TO_STATE:
                state, label = CallbackHandlers._ACT_TO_STATE[base]
                StateManager.set(user_id, state)
                context.user_data['pending_action'] = base
                await safe_edit(query,
                    _fmt(await _trans(
                        'action_prompt', lang,
                        "🛠️ الإجراء: <b>{action}</b>\n"
                        "أرسل ID/username المستخدم:"),
                        action=label),
                    parse_mode='HTML', bot=context.bot); return
            if base == "act_log":
                try:
                    rows = await DB.fetchall(
                        "SELECT action, target_id, created_at "
                        "FROM admin_logs "
                        "WHERE action LIKE 'penalty_%' "
                        "ORDER BY id DESC LIMIT 15")
                except Exception: rows = []
                if rows:
                    lines = []
                    for r in rows:
                        rd = _row_to_dict(r) or {}
                        lines.append(
                            f"• {_safe_str(rd.get('action'))} → "
                            f"<code>{_safe_str(rd.get('target_id'))}</code> "
                            f"({_safe_str(rd.get('created_at'))})")
                    text = (await _trans('action_log_title', lang,
                        "📋 سجل الإجراءات") + "\n\n" + "\n".join(lines))
                else:
                    text = await _trans('no_data', lang, "📭")
                await safe_edit(query, text,
                    parse_mode='HTML', bot=context.bot); return
            if base.startswith("pen_"):
                penalty_type = base[4:]
                if penalty_type not in {
                    "ban", "mute", "kick", "restrict", "warn"
                }:
                    await safe_edit(
                        query,
                        await _trans('invalid_data', lang, "❌"),
                        bot=context.bot)
                    return
                context.user_data['penalty_type'] = penalty_type
                StateManager.set(user_id,
                                  UserState.WAIT_PENALTY_DURATION)
                await safe_edit(query,
                    await _trans('send_penalty_duration_prompt', lang,
                        "⏱️ أرسل مدة العقوبة بالثواني (0 = دائم):"),
                    bot=context.bot); return
            await safe_edit(query,
                await _trans('not_available', lang, "⚠️"),
                bot=context.bot)
        except Exception as e:
            logger.error(
                f"_handle_advanced_actions: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    @staticmethod
    async def _handle_contests(update, context, query, user_id, lang):
        data = (query.data or "")
        try:
            declare_sel = getattr(CB, 'DECLARE_WINNER_SEL',
                                   'declare_winner_sel')
            if data.startswith(declare_sel + ":"):
                if not CONFIG.is_developer(user_id):
                    await safe_edit(
                        query,
                        await _trans('unauthorized', lang, "❌"),
                        bot=context.bot)
                    return
                contest_id = _coerce_int(data.split(":")[-1])
                if contest_id <= 0:
                    await safe_edit(query,
                        await _trans('invalid_data', lang, "❌"),
                        bot=context.bot); return
                winner_id = None
                if hasattr(DB, 'select_random_contest_participant'):
                    try:
                        winner_id = await DB.select_random_contest_participant(
                            contest_id)
                    except Exception as e:
                        logger.warning("Select_random: " + str(e))
                else:
                    try:
                        row = await DB.fetchone(
                            "SELECT user_id FROM contest_participants "
                            "WHERE contest_id=? "
                            "ORDER BY RANDOM() LIMIT 1",
                            (contest_id,))
                        if row:
                            winner_id = _coerce_int(
                                (_row_to_dict(row) or {}).get('user_id'),
                                0)
                    except Exception as e:
                        logger.warning(f"fallback participant: {e}")
                if not winner_id:
                    await safe_edit(query,
                        await _trans('no_participants', lang,
                                     "📭 لا يوجد مشاركون"),
                        bot=context.bot); return
                ok = False
                if hasattr(DB, 'declare_winner'):
                    try:
                        ok = await DB.declare_winner(
                            contest_id, winner_id)
                    except Exception as e:
                        logger.warning(f"declare_winner: {e}")
                if ok:
                    text = _fmt(await _trans(
                        'winner_declared', lang,
                        "🏆 تم إعلان الفائز: <code>{uid}</code>"),
                        uid=winner_id)
                    await safe_edit(query, text,
                        parse_mode='HTML', bot=context.bot)
                else:
                    await safe_edit(query,
                        await _trans('declare_winner_failed', lang, "❌"),
                        bot=context.bot)
                return

            if data == "contest_join" or data.startswith("contest_join:"):
                contest_id = 0
                if ':' in data:
                    try:
                        contest_id = _coerce_int(data.split(":", 1)[1])
                    except Exception:
                        contest_id = 0
                if contest_id <= 0:
                    contest_id = _coerce_int(
                        context.user_data.get('contest_id'), 0)
                if contest_id <= 0:
                    await safe_edit(query,
                        await _trans('invalid_data', lang, "❌"),
                        bot=context.bot)
                    return

                already = False
                ok = False
                try:
                    if hasattr(DB, 'check_contest_joined'):
                        try:
                            already = await DB.check_contest_joined(
                                contest_id, user_id,
                                include_finished=False)
                        except Exception as _ce:
                            logger.debug(
                                f"check_contest_joined: {_ce}")
                    if not already and hasattr(DB, 'join_contest'):
                        ok = await DB.join_contest(contest_id, user_id)
                except Exception as e:
                    logger.warning(f"join_contest: {e}")

                if ok:
                    await safe_edit(query,
                        await _trans('contest_joined', lang,
                                     "✅ تم تسجيل مشاركتك بنجاح!"),
                        bot=context.bot)
                elif already:
                    await safe_edit(query,
                        await _trans('contest_already_joined', lang,
                                     "ℹ️ أنت مشارك مسبقاً في هذه المسابقة."),
                        bot=context.bot)
                else:
                    await safe_edit(query,
                        await _trans('contest_join_failed', lang,
                                     "❌ فشل تسجيل المشاركة "
                                     "(ربما انتهت المسابقة)."),
                        bot=context.bot)
                return

            if data == "contest_winners":
                winners = await DB.get_contest_winners(10)
                if winners:
                    lines = []
                    for w in winners:
                        wd = _row_to_dict(w) or {}
                        lines.append(
                            f"• {_safe_str(wd.get('title'))} - "
                            f"{_mask_id(wd.get('winner_id'))}")
                    text = (await _trans('winners_title', lang, "🏆")
                            + "\n\n" + "\n".join(lines))
                else:
                    text = await _trans('no_winners', lang, "📭")
                await safe_edit(query, text,
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            KeyboardFactory.get_text("back", lang),
                            callback_data=CB.BACK)]]),
                    bot=context.bot); return
            await safe_edit(query,
                await _trans('not_available', lang, "⚠️"),
                bot=context.bot)
        except Exception as e:
            logger.error(f"_handle_contests: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    @staticmethod
    async def _handle_panel(update, context, query, user_id, data, lang):
        try:
            chat_id = None
            if ':' in data:
                try:
                    chat_id = _coerce_int(data.split(':', 1)[1])
                except Exception: chat_id = None
            if not chat_id:
                chat_id = _coerce_int(
                    context.user_data.get('panel_chat'), 0)
            if not chat_id:
                try:
                    if (query and query.message and query.message.chat):
                        if query.message.chat.type in (
                                'group', 'supergroup'):
                            chat_id = query.message.chat.id
                except Exception: pass
            if not chat_id:
                await safe_edit(query,
                    await _trans('no_chat_context', lang,
                                 "❌ لا يمكن تحديد المجموعة"),
                    bot=context.bot); return
            if not await is_authorized_in_group(
                    context.bot, chat_id, user_id):
                await safe_edit(query,
                    await _trans('no_permission', lang, "❌"),
                    bot=context.bot); return
            if data == "panel_close":
                try:
                    await query.edit_message_reply_markup(
                        reply_markup=None)
                except Exception: pass
                return
            if data == "panel_lock":
                try:
                    await context.bot.set_chat_permissions(
                        chat_id,
                        permissions=_build_locked_permissions())
                    await safe_edit(query,
                        await _trans('panel_locked', lang,
                                     "🔒 تم قفل المجموعة"),
                        bot=context.bot)
                except Exception as e:
                    await safe_edit(query, f"❌ {str(e)[:80]}",
                                    bot=context.bot)
                return
            if data == "panel_unlock":
                try:
                    await context.bot.set_chat_permissions(
                        chat_id,
                        permissions=_build_unlocked_permissions())
                    await safe_edit(query,
                        await _trans('panel_unlocked', lang,
                                     "🔓 تم فتح المجموعة"),
                        bot=context.bot)
                except Exception as e:
                    await safe_edit(query, f"❌ {str(e)[:80]}",
                                    bot=context.bot)
                return
        except Exception as e:
            logger.error(f"_handle_panel: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass

    @staticmethod
    async def _handle_publish_claim_admin_action(
        update, context, query, user_id, lang, data,
    ):
        """Developer-only reconciliation for ambiguous durable publish claims."""
        prefixes = (
            "admin_pub_claim:",
            "admin_pub_done:",
            "admin_pub_release:",
            "admin_pub_release_confirm:",
        )
        if (data != "admin_publish_claims"
                and not data.startswith("admin_publish_claims:")
                and not data.startswith(prefixes)):
            return False

        # Recheck authorization at the action boundary; callback payloads are
        # untrusted and may outlive the screen that created them.
        if not CONFIG.is_developer(user_id):
            await safe_edit(
                query, await _trans('unauthorized', lang or 'ar', "❌"),
                bot=context.bot)
            return True
        lang = lang or await DB.get_user_language(user_id) or 'ar'

        if data == "admin_publish_claims" or data.startswith("admin_publish_claims:"):
            offset = 0
            if ":" in data:
                offset = max(0, _coerce_int(data.split(":", 1)[1], 0))
            total = _coerce_int(
                await DB.fetchval(
                    "SELECT COUNT(*) FROM posts WHERE published = 2",
                    default=0),
                0,
            )
            max_offset = ((total - 1) // 15) * 15 if total else 0
            offset = min(offset, max_offset)
            rows = await DB.fetchall(
                "SELECT p.id AS post_id, p.channel_db_id, p.text, "
                "p.publish_claim_version, p.created_at, "
                "uc.channel_name, uc.channel_id "
                "FROM posts p LEFT JOIN user_channels uc "
                "ON uc.id = p.channel_db_id "
                "WHERE p.published = 2 "
                "ORDER BY p.id ASC LIMIT ? OFFSET ?",
                (15, offset))
            lines = ["⚠️ <b>منشورات تحتاج تسوية</b>",
                     "لا تختَر تحرير الحجز إلا بعد التحقق أن تيليجرام لم يستلم المنشور.",
                     f"المعروض: {min(offset + 1, total)}–{min(offset + len(rows or []), total)} من {total}",
                     ""]
            keyboard = []
            for item in rows or []:
                row = _row_to_dict(item) or {}
                post_id = _coerce_int(row.get("post_id"), 0)
                channel_db_id = _coerce_int(row.get("channel_db_id"), 0)
                if post_id <= 0 or channel_db_id <= 0:
                    continue
                channel_missing = row.get("channel_id") is None
                name = _html.escape(_safe_display_name(
                    row.get("channel_name"),
                    "قناة محذوفة" if channel_missing else "قناة",
                    35, escape=False))
                channel_label = (
                    "القناة غير موجودة" if channel_missing
                    else _html.escape(_safe_str(row.get("channel_id"), "—"))
                )
                snippet = _html.escape(_safe_str(
                    row.get("text"), "منشور بلا نص")[:90])
                lines.append(
                    f"• #{post_id} — <b>{name}</b> "
                    f"(<code>{channel_label}</code>)\n"
                    f"  {snippet}")
                keyboard.append([InlineKeyboardButton(
                    f"مراجعة المنشور #{post_id}",
                    callback_data=(
                        f"admin_pub_claim:{post_id}:{channel_db_id}:"
                        f"{_coerce_int(row.get('publish_claim_version'), 0)}"
                    ))])
            if total <= 0:
                lines.append("✅ لا توجد حجوزات عالقة حالياً.")
            navigation = []
            if offset > 0:
                navigation.append(InlineKeyboardButton(
                    "⬅️ السابق",
                    callback_data=f"admin_publish_claims:{max(0, offset - 15)}"))
            if offset + 15 < total:
                navigation.append(InlineKeyboardButton(
                    "التالي ➡️",
                    callback_data=f"admin_publish_claims:{offset + 15}"))
            if navigation:
                keyboard.append(navigation)
            keyboard.append([InlineKeyboardButton(
                "↻ تحديث", callback_data=f"admin_publish_claims:{offset}")])
            keyboard.append([InlineKeyboardButton(
                KeyboardFactory.get_text("back", lang),
                callback_data=CB.ADMIN_CHANNELS)])
            await safe_edit(
                query, "\n".join(lines),
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="HTML", bot=context.bot)
            return True

        parts = data.split(":")
        expected_action = parts[0]
        if len(parts) != 4:
            await safe_edit(query, "❌ بيانات التسوية غير صالحة.",
                            bot=context.bot)
            return True
        post_id = _coerce_int(parts[1], 0)
        channel_db_id = _coerce_int(parts[2], 0)
        claim_version = _coerce_int(parts[3], 0)
        if post_id <= 0 or channel_db_id <= 0 or claim_version < 0:
            await safe_edit(query, "❌ معرّفات المنشور أو القناة غير صالحة.",
                            bot=context.bot)
            return True

        row = await DB.fetchone(
            "SELECT p.id AS post_id, p.channel_db_id, p.text, "
            "p.publish_claim_version, p.media_type, p.created_at, "
            "uc.channel_name, uc.channel_id "
            "FROM posts p LEFT JOIN user_channels uc "
            "ON uc.id = p.channel_db_id "
            "WHERE p.id = ? AND p.channel_db_id = ? AND p.published = 2 "
            "AND p.publish_claim_version = ?",
            (post_id, channel_db_id, claim_version))
        row_d = _row_to_dict(row) or {}
        if not row_d:
            await safe_edit(
                query,
                "⚠️ لم يعد هذا الحجز عالقاً أو أن المنشور لا يتبع القناة المحددة. "
                "حدّث القائمة للتحقق من الحالة الحالية.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "↻ تحديث الحجوزات",
                        callback_data="admin_publish_claims")]]),
                bot=context.bot)
            return True

        channel_name = _html.escape(_safe_display_name(
            row_d.get("channel_name"), "قناة", 50, escape=False))
        snippet = _html.escape(_safe_str(
            row_d.get("text"), "منشور بلا نص")[:500])
        details = (
            "⚠️ <b>تسوية نتيجة نشر غير محسومة</b>\n\n"
            f"المنشور: <code>{post_id}</code>\n"
            f"القناة: <b>{channel_name}</b> "
            f"(<code>{row_d.get('channel_id')}</code>)\n"
            f"النوع: <code>{_html.escape(_safe_str(row_d.get('media_type'), 'text'))}</code>\n"
            f"المحتوى: {snippet or '—'}\n\n"
            "لا يمكن الجزم بحالة التسليم من قاعدة البيانات وحدها."
        )

        if row_d.get("channel_id") is None:
            details += (
                "\n\n❌ القناة المرتبطة بهذا الحجز لم تعد موجودة. "
                "لا يمكن تأكيد النشر أو تحرير الحجز بأمان من هذه الشاشة؛ "
                "يلزم فحص سجل القناة وقاعدة البيانات قبل أي إجراء."
            )
            await safe_edit(
                query, details,
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "↩️ رجوع للقائمة",
                        callback_data="admin_publish_claims")]]),
                parse_mode="HTML", bot=context.bot)
            return True

        if expected_action == "admin_pub_claim":
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "✅ تأكيد أن تيليجرام استلم المنشور",
                    callback_data=(
                        f"admin_pub_done:{post_id}:{channel_db_id}:"
                        f"{claim_version}"))],
                [InlineKeyboardButton(
                    "⚠️ لم يُرسل — مراجعة تحرير الحجز",
                    callback_data=(
                        f"admin_pub_release:{post_id}:{channel_db_id}:"
                        f"{claim_version}"))],
                [InlineKeyboardButton(
                    "↩️ رجوع للقائمة",
                    callback_data="admin_publish_claims")],
            ])
            await safe_edit(query, details, reply_markup=keyboard,
                            parse_mode="HTML", bot=context.bot)
            return True

        if expected_action == "admin_pub_done":
            try:
                completed = await DB.mark_published_and_advance(
                    channel_db_id, post_id,
                    claim_version=claim_version)
            except Exception:
                completed = False
                logger.error(
                    "PUBLISH-CLAIM-ADMIN-COMPLETE-ERROR post=%s channel=%s",
                    post_id, channel_db_id, exc_info=True)
            if completed:
                logger.warning(
                    "PUBLISH-CLAIM-ADMIN-RECONCILED-DELIVERED "
                    "post=%s channel=%s by=%s",
                    post_id, channel_db_id, user_id)
                message = "✅ تم تثبيت النشر وتحديث الجدولة بنجاح."
            else:
                message = (
                    "❌ لم يتم تغيير الحالة. قد يكون الحجز قد سُوّي بالفعل "
                    "أو تعذّر تأكيد المعاملة؛ افحص القائمة مجدداً.")
            await safe_edit(
                query, message,
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "العودة إلى الحجوزات",
                        callback_data="admin_publish_claims")]]),
                bot=context.bot)
            return True

        if expected_action == "admin_pub_release":
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "تأكيد: تيليجرام لم يستلم المنشور",
                    callback_data=(
                        f"admin_pub_release_confirm:{post_id}:{channel_db_id}:"
                        f"{claim_version}"))],
                [InlineKeyboardButton(
                    "إلغاء والاحتفاظ بالحجز",
                    callback_data=(
                         f"admin_pub_claim:{post_id}:{channel_db_id}:"
                         f"{claim_version}"))],
            ])
            await safe_edit(
                query,
                details + "\n\n<b>تنبيه:</b> تحرير الحجز يسمح بإعادة نشره. "
                "لا تؤكد إلا بعد التحقق من سجل القناة أن الرسالة لم تصل.",
                reply_markup=keyboard, parse_mode="HTML", bot=context.bot)
            return True

        if expected_action == "admin_pub_release_confirm":
            try:
                released = await DB.release_post_publish_claim(
                    post_id, channel_db_id,
                    claim_version=claim_version)
            except Exception:
                released = False
                logger.error(
                    "PUBLISH-CLAIM-ADMIN-RELEASE-ERROR post=%s channel=%s",
                    post_id, channel_db_id, exc_info=True)
            if released:
                logger.warning(
                    "PUBLISH-CLAIM-ADMIN-RECONCILED-NOT-DELIVERED "
                    "post=%s channel=%s by=%s",
                    post_id, channel_db_id, user_id)
                message = (
                    "⚠️ تم تحرير الحجز. أصبح المنشور مؤهلاً لمحاولة نشر جديدة.")
            else:
                message = (
                    "❌ لم يُحرر الحجز؛ ربما تغيرت حالته أو تعذّر تأكيد العملية. "
                    "تحقق من القائمة.")
            await safe_edit(
                query, message,
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "العودة إلى الحجوزات",
                        callback_data="admin_publish_claims")]]),
                bot=context.bot)
            return True

        return True

    @staticmethod
    async def _handle_admin(update, context, query, user_id, lang=None):
        if not CONFIG.is_developer(user_id):
            await safe_edit(query,
                await _trans('unauthorized', lang or 'ar', "❌"),
                bot=context.bot); return
        if not lang: lang = await DB.get_user_language(user_id) or 'ar'
        data = query.data
        if await CallbackHandlers._handle_publish_claim_admin_action(
                update, context, query, user_id, lang, data):
            return
        try:
            if data == "admin_health":
                try:
                    from handlers.handlers_command import CommandHandlers
                    fake_update = type("U", (), {
                        "effective_user": query.from_user,
                        "effective_chat": query.message.chat if query.message else None,
                    })()
                    await CommandHandlers.health(fake_update, context)
                except Exception as e:
                    logger.error("admin_health callback: %s", e)
                return
            if data == "admin_metrics_live":
                await CallbackHandlers._show_metrics_dashboard(
                    query, context, user_id, lang); return
            if data == "admin_metrics_reset":
                _metrics_reset()
                await CallbackHandlers._show_metrics_dashboard(
                    query, context, user_id, lang); return
            if _match_cb(data, getattr(CB, 'ADMIN_UPDATE_CH_BTN', None),
                          "admin_update_ch_btn"):
                await CallbackHandlers._show_admin_update_channel_menu(
                    query, context, user_id, lang); return
            if data == "admin_recheck_update_ch":
                _invalidate_updates_channel_health_cache()
                await safe_edit(query,
                    await _trans('rechecking_channel', lang,
                                  "🔍 جاري إعادة الفحص..."),
                    bot=context.bot)
                await asyncio.sleep(0.3)
                await CallbackHandlers._show_admin_update_channel_menu(
                    query, context, user_id, lang)
                return
            if _match_cb(data,
                          getattr(CB, 'ADMIN_CHANGE_UPDATE_CH', None),
                          "admin_change_update_ch"):
                StateManager.set(user_id, UserState.WAIT_UPDATE_CH)
                await safe_edit(query,
                    await _trans('send_update_ch_prompt', lang,
                                 "📢 أرسل معرف قناة التحديثات:"),
                    bot=context.bot); return
            if _match_cb(data,
                          getattr(CB, 'ADMIN_REMOVE_UPDATE_CH', None),
                          "admin_remove_update_ch"):
                try: ok = await DB.set_setting('updates_channel', '')
                except Exception: ok = False
                _invalidate_updates_channel_health_cache()
                await safe_edit(query,
                    await _trans('update_channel_removed' if ok
                                 else 'save_failed', lang,
                                 "🗑️ تم حذف قناة التحديثات" if ok
                                 else "❌ فشل الحذف"),
                    bot=context.bot); return
            if data == "admin_grant_free":
                StateManager.set(user_id, UserState.WAIT_GRANT_FREE)
                await safe_edit(query,
                    await _trans('grant_usage', lang, "🎁"),
                    bot=context.bot); return
            if data == "admin_ban_user":
                StateManager.set(user_id, UserState.WAIT_BAN_USER_ID)
                await safe_edit(query,
                    await _trans('ban_user_title', lang, "🚫")
                    + "\n\n"
                    + await _trans('ban_user_prompt', lang, "")
                    + "\n"
                    + await _trans('ban_user_example', lang, ""),
                    bot=context.bot); return
            if data == "admin_unban_user":
                StateManager.set(user_id, UserState.WAIT_UNBAN_USER_ID)
                await safe_edit(query,
                    await _trans('unban_user_title', lang, "✅")
                    + "\n\n"
                    + await _trans('unban_user_prompt', lang, "")
                    + "\n"
                    + await _trans('unban_user_example', lang, ""),
                    bot=context.bot); return
            if data == CB.ADMIN_USERS:
                try:
                    stats = await DB.get_user_stats() or {}
                    if not isinstance(stats, dict):
                        stats = _row_to_dict(stats) or {}
                except Exception: stats = {}
                text = (await _trans('users_title', lang, "👥")
                        + "\n\n"
                        + _fmt(await _trans('users_total', lang,
                            "👥 {count}"), count=stats.get('users', 0))
                        + "\n"
                        + _fmt(await _trans('users_banned', lang,
                            "⛔ {count}"), count=stats.get('banned', 0)))
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('banned_users_btn', lang, "⛔"),
                        callback_data=CB.ADMIN_BANNED)],
                    [InlineKeyboardButton(
                        KeyboardFactory.get_text("back", lang),
                        callback_data=CB.ADMIN)]])
                await safe_edit(query, text, reply_markup=kb,
                    bot=context.bot); return
            if data == CB.ADMIN_BANNED:
                banned_users = await DB.fetchall(
                    "SELECT user_id FROM users WHERE banned=1 LIMIT 20")
                if banned_users:
                    text = (await _trans('banned_users_title', lang,
                                          "⛔") + "\n\n"
                            + "\n".join(
                                _safe_str(
                                    (_row_to_dict(u) or {}).get('user_id'))
                                for u in banned_users))
                else:
                    text = await _trans('no_banned_users', lang, "📭")
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('unban_all_btn', lang, "✅"),
                        callback_data=CB.ADMIN_UNBAN_ALL)],
                    [InlineKeyboardButton(
                        KeyboardFactory.get_text("back", lang),
                        callback_data=CB.ADMIN)]])
                await safe_edit(query, text, reply_markup=kb,
                    bot=context.bot); return
            if data == CB.ADMIN_UNBAN_ALL:
                await DB.execute(
                    "UPDATE users SET banned=0 WHERE banned=1")
                await safe_edit(query,
                    await _trans('unban_all_success', lang, "✅"),
                    bot=context.bot); return
            if data == CB.ADMIN_STATS:
                try:
                    stats = await DB.get_general_stats() or {}
                    if not isinstance(stats, dict):
                        stats = _row_to_dict(stats) or {}
                except Exception: stats = {}
                text = (await _trans('general_stats_title', lang, "📊")
                        + "\n\n"
                        + _fmt(await _trans('stats_users', lang,
                            "👥 {count}"), count=stats.get('users', 0))
                        + "\n"
                        + _fmt(await _trans('stats_channels', lang,
                            "📡 {count}"),
                            count=stats.get('channels', 0))
                        + "\n"
                        + _fmt(await _trans('stats_groups', lang,
                            "👥 {count}"),
                            count=stats.get('groups', 0))
                        + "\n"
                        + _fmt(await _trans('stats_posts', lang,
                            "📝 {count}"), count=stats.get('posts', 0))
                        + "\n"
                        + _fmt(await _trans('stats_published', lang,
                            "✅ {count}"),
                            count=stats.get('published', 0))
                        + "\n"
                        + _fmt(await _trans('stats_invoices', lang,
                            "🧾 {count}"),
                            count=stats.get('invoices', 0))
                        + "\n"
                        + _fmt(await _trans('stats_tickets', lang,
                            "🎫 {count}"),
                            count=stats.get('tickets', 0)))
                kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.ADMIN)]])
                await safe_edit(query, text, reply_markup=kb,
                    bot=context.bot); return
            if data == CB.ADMIN_CHANNELS:
                context.user_data['adm_ch_page'] = 0
                await CallbackHandlers._show_admin_channels(
                    update, context, query, user_id, lang); return
            if data.startswith("admin_toggle_ch:"):
                ch_db_id = _coerce_int(data.split(":")[-1])
                if ch_db_id <= 0:
                    await safe_edit(query,
                        await _trans('invalid_data', lang, "❌"),
                        bot=context.bot); return
                row = await DB.fetchone(
                    "SELECT banned FROM user_channels WHERE id=?",
                    (ch_db_id,))
                row_d = _row_to_dict(row) or {}
                if not row_d:
                    await safe_edit(query,
                        await _trans('not_found', lang, "❌"),
                        bot=context.bot); return
                new_val = 0 if _is_banned(row_d) else 1
                await DB.execute(
                    "UPDATE user_channels SET banned=? WHERE id=?",
                    (new_val, ch_db_id))
                await CallbackHandlers._show_admin_channels(
                    update, context, query, user_id, lang); return
            if data == CB.ADMIN_GROUPS:
                context.user_data['adm_gr_page'] = 0
                await CallbackHandlers._show_admin_groups(
                    update, context, query, user_id, lang); return
            if data.startswith("admin_toggle_gr:"):
                chat_id = _coerce_int(data.split(":")[-1])
                if chat_id == 0:
                    await safe_edit(query,
                        await _trans('invalid_data', lang, "❌"),
                        bot=context.bot); return
                row = await DB.fetchone(
                    "SELECT banned FROM bot_groups WHERE chat_id=?",
                    (chat_id,))
                row_d = _row_to_dict(row) or {}
                if row_d:
                    new_val = 0 if _is_banned(row_d) else 1
                    db_ok = False
                    try:
                        await DB.execute(
                            "UPDATE bot_groups SET banned=? "
                            "WHERE chat_id=?",
                            (new_val, chat_id))
                        db_ok = True
                    except Exception as e:
                        logger.warning(
                            "admin_toggle_gr: update failed "
                            f"for {chat_id}: {e}")
                    if new_val == 1 and db_ok:
                        try:
                            await context.bot.leave_chat(chat_id)
                        except Exception as e:
                            logger.warning(
                                f"admin_toggle_gr: leave_chat "
                                f"failed for {chat_id}: {e}")
                await CallbackHandlers._show_admin_groups(
                    update, context, query, user_id, lang); return
            if data == CB.ADMIN_ADD_ADMIN:
                StateManager.set(user_id, UserState.WAIT_ADMIN_ADD)
                await safe_edit(query,
                    await _trans('add_admin_prompt', lang, "👑"),
                    bot=context.bot); return
            if data == CB.ADMIN_REM_ADMIN:
                StateManager.set(user_id, UserState.WAIT_ADMIN_REM)
                await safe_edit(query,
                    await _trans('remove_admin_prompt', lang, "🗑️"),
                    bot=context.bot); return
            if data == CB.ADMIN_LIST_ADMINS:
                admins = await DB.get_admin_list()
                if admins:
                    text = (await _trans('admins_list_title', lang, "👑")
                            + "\n\n"
                            + "\n".join(
                                f"• {_safe_str((_row_to_dict(a) or {}).get('user_id'))}"
                                for a in admins))
                else:
                    text = await _trans('no_admins', lang, "📭")
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('add_btn', lang, "➕"),
                        callback_data=CB.ADMIN_ADD_ADMIN),
                     InlineKeyboardButton(
                        await _trans('remove_btn', lang, "🗑️"),
                        callback_data=CB.ADMIN_REM_ADMIN)],
                    [InlineKeyboardButton(
                        KeyboardFactory.get_text("back", lang),
                        callback_data=CB.ADMIN)]])
                await safe_edit(query, text, reply_markup=kb,
                    bot=context.bot); return
            if data == CB.ADMIN_BROADCAST:
                StateManager.set(user_id, UserState.WAIT_BROADCAST)
                await safe_edit(query,
                    await _trans('broadcast_prompt', lang, "📨"),
                    bot=context.bot); return
            if data == CB.ADMIN_INVOICES:
                invoices = await DB.fetchall(
                    "SELECT number, amount, status FROM invoices "
                    "ORDER BY id DESC LIMIT 20")
                if invoices:
                    lines = []
                    for i in invoices:
                        id_ = _row_to_dict(i) or {}
                        lines.append(
                            f"• {_safe_str(id_.get('number'))} - "
                            f"{_safe_str(id_.get('amount'), '0')} ⭐ - "
                            f"{_safe_str(id_.get('status'))}")
                    text = (await _trans('invoices_title', lang, "🧾")
                            + "\n\n" + "\n".join(lines))
                else:
                    text = await _trans('no_invoices_admin', lang, "📭")
                kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.ADMIN)]])
                await safe_edit(query, text, reply_markup=kb,
                    bot=context.bot); return
            if data == CB.ADMIN_BACKUP:
                await safe_edit(query,
                    await _trans('backup_started', lang, "⏳"),
                    bot=context.bot)
                task = asyncio.create_task(
                    CallbackHandlers._do_backup(context, user_id, lang))
                _register_task(user_id, task); return
            if data in (CB.ADMIN_RESTORE, CB.ADMIN_RESTORE_SEL):
                await CallbackHandlers._show_restore_backups(
                    update, context, query, user_id, lang); return
            if (data.startswith("admin_restore_file:") or
                    data.startswith("admin_restore_confirm:")):
                _is_restore_confirmation = data.startswith(
                    "admin_restore_confirm:")
                fname = data.split(":", 1)[1]
                # Callback payloads are user-controlled input. Restrict the
                # name to generated backup files and keep Telegram callback
                # data below its 64-byte limit.
                if (not fname or len(fname) > 40 or
                        not re.fullmatch(
                            r"backup_[A-Za-z0-9_.-]+\.(?:db|db\.gz|dump|dump\.gz|sql|sql\.gz)",
                            fname)):
                    await safe_edit(query, "❌ اسم النسخة غير صالح.",
                                    bot=context.bot); return
                backup_file = PATHS.BACKUPS / fname
                try:
                    resolved = backup_file.resolve(strict=True)
                    base = PATHS.BACKUPS.resolve(strict=True)
                except OSError:
                    await safe_edit(query, "❌ النسخة غير موجودة.",
                                    bot=context.bot); return
                if (resolved.parent != base or not resolved.is_file() or
                        resolved.stat().st_size <= 0):
                    await safe_edit(query, "❌ ملف النسخة غير صالح.",
                                    bot=context.bot); return
                if not _is_restore_confirmation:
                    _confirm_text = (
                        "⚠️ <b>تأكيد استعادة قاعدة البيانات</b>\n\n"
                        f"النسخة: <code>{_html.escape(fname)}</code>\n"
                        "قد تستبدل هذه العملية البيانات الحالية. "
                        "تأكد من اختيار النسخة الصحيحة قبل المتابعة.")
                    _confirm_kb = InlineKeyboardMarkup([
                        [InlineKeyboardButton(
                            "⚠️ نعم، تأكيد الاستعادة",
                            callback_data=f"admin_restore_confirm:{fname}")],
                        [InlineKeyboardButton(
                            "إلغاء", callback_data=CB.ADMIN_RESTORE)]])
                    await safe_edit(
                        query, _confirm_text, reply_markup=_confirm_kb,
                        parse_mode="HTML", bot=context.bot)
                    return
                try: _db_type = getattr(DB, "DB_TYPE", "sqlite")
                except Exception: _db_type = "sqlite"
                if _db_type == "postgres":
                    # 🆕 v9.7.33-PG-RESTORE: استعادة مدعومة الآن على
                    # PostgreSQL (SQLite .db / pg_dump نصي / PGDMP) —
                    # التنفيذ في مهمة خلفية بعد إغلاق اتصالات البوت.
                    await safe_edit(query,
                        await _trans('restore_pg_started', lang,
                                     "⏳ جارٍ الاستعادة على PostgreSQL…"),
                        bot=context.bot)
                    task = asyncio.create_task(
                        CallbackHandlers._do_pg_restore(
                            context, user_id, lang, backup_file))
                    _register_task(user_id, task); return
                if _db_type != "sqlite":
                    await safe_edit(query,
                        await _trans('restore_mysql_unsupported',
                                     lang, "⚠️"),
                        bot=context.bot); return
                db_closed = False
                try:
                    pre_restore = (PATHS.BACKUPS
                        / f"pre_restore_"
                          f"{TimeUtils.mecca_now().strftime('%Y%m%d_%H%M%S_%f')}.db")
                    close_fn = getattr(DB, 'close', None)
                    if not callable(close_fn):
                        raise RuntimeError("لا تتوفر دالة إغلاق اتصالات قاعدة البيانات")
                    db_closed = True  # reconnect even if strict close reports an error
                    await close_fn(raise_on_error=True)
                    # Snapshot only after SQLite connections are closed so
                    # committed WAL data is not omitted from the safety copy.
                    shutil.copy2(PATHS.DB, pre_restore)
                    # SQLite safety copies contain the full database; keep
                    # them private just like the database_backup.py outputs.
                    os.chmod(pre_restore, 0o600)
                    if not pre_restore.is_file() or pre_restore.stat().st_size <= 0:
                        raise RuntimeError("تعذر التحقق من نسخة الأمان الحالية")
                    # Stage the restored database beside the live file and
                    # atomically replace it; never copy over the live DB in-place.
                    _staged_db = PATHS.DB.with_name(
                        f".{PATHS.DB.name}.restore_"
                        f"{TimeUtils.mecca_now().strftime('%Y%m%d_%H%M%S_%f')}.tmp")
                    try:
                        def _stage_and_validate_sqlite_backup():
                            if backup_file.suffix.lower() == ".gz":
                                max_bytes = 2 * 1024 ** 3
                                total = 0
                                with gzip.open(backup_file, "rb") as src:
                                    with open(_staged_db, "wb") as dst:
                                        while True:
                                            chunk = src.read(1024 * 1024)
                                            if not chunk:
                                                break
                                            total += len(chunk)
                                            if total > max_bytes:
                                                raise RuntimeError(
                                                    "حجم قاعدة البيانات بعد فك الضغط يتجاوز الحد المسموح")
                                            dst.write(chunk)
                            else:
                                shutil.copy2(backup_file, _staged_db)

                            if (not _staged_db.is_file() or
                                    _staged_db.stat().st_size <= 0):
                                raise RuntimeError(
                                    "ملف الاستعادة المؤقت غير صالح")
                            os.chmod(_staged_db, 0o600)

                            import sqlite3
                            _check_conn = sqlite3.connect(
                                f"file:{_staged_db}?mode=ro",
                                uri=True, timeout=5)
                            try:
                                _check = _check_conn.execute(
                                    "PRAGMA quick_check").fetchone()
                                if not _check or _check[0] != "ok":
                                    raise RuntimeError(
                                        "فشل فحص سلامة نسخة SQLite")
                            finally:
                                _check_conn.close()

                        await asyncio.to_thread(
                            _stage_and_validate_sqlite_backup)
                        os.replace(_staged_db, PATHS.DB)
                    finally:
                        try:
                            _staged_db.unlink(missing_ok=True)
                        except OSError:
                            pass
                    if db_closed:
                        reconnected = False
                        try:
                            reconnect_fn = getattr(
                                DB, 'reconnect', None)
                            if callable(reconnect_fn):
                                reconnected = bool(await reconnect_fn())
                            if not reconnected:
                                for _name in ('initialize_db',
                                              'initialize',
                                              'pre_initialize'):
                                    _fn = getattr(DB, _name, None)
                                    if callable(_fn):
                                        reconnected = bool(await _fn())
                                        if reconnected:
                                            break
                        except Exception as e:
                            logger.error(
                                f"❌ DB reconnect: {e}",
                                exc_info=True)
                        if not reconnected:
                            logger.critical(
                                "🚨 DB مغلق بعد الاسترجاع!")
                            await safe_edit(query,
                                "🚨 <b>خطأ حرج</b>\n\n"
                                "تم نسخ النسخة الاحتياطية لكن "
                                "تعذّر إعادة الاتصال.\n"
                                "أعد تشغيل البوت يدوياً.",
                                parse_mode='HTML',
                                bot=context.bot)
                            return
                    await safe_edit(query,
                        await _trans('restore_success', lang, "✅"),
                        bot=context.bot)
                except Exception as e:
                    # A failed copy/replace must not leave the DB pool closed.
                    if db_closed:
                        _reconnected_after_error = False
                        try:
                            _reconnect = getattr(DB, 'reconnect', None)
                            if callable(_reconnect):
                                _reconnected_after_error = bool(
                                    await _reconnect())
                            if not _reconnected_after_error:
                                for _name in ('initialize_db',
                                              'initialize',
                                              'pre_initialize'):
                                    _fn = getattr(DB, _name, None)
                                    if callable(_fn):
                                        await _fn()
                                        _reconnected_after_error = True
                                        break
                        except Exception as _re:
                            logger.critical(
                                "SQLite restore failed and DB reconnect failed: %s",
                                type(_re).__name__, exc_info=True)
                        if not _reconnected_after_error:
                            logger.critical(
                                "SQLite restore failed; database remains disconnected")
                    await safe_edit(query, f"❌ {str(e)[:100]}",
                                    bot=context.bot)
                return
            if data == CB.ADMIN_RAM:
                ram = get_ram_usage() or {}
                text = (await _trans('ram_title', lang, "🖥️")
                        + "\n\n"
                        + _fmt(await _trans('ram_total', lang,
                            "💾 {value}"), value=ram.get('total', 0))
                        + "\n"
                        + _fmt(await _trans('ram_used', lang,
                            "📊 {value}"), value=ram.get('used', 0))
                        + "\n"
                        + _fmt(await _trans('ram_percent', lang,
                            "📈 {value}"),
                            value=ram.get('percent', 0)))
                await safe_edit(query, text,
                                bot=context.bot); return
            if data == CB.ADMIN_METRICS:
                try:
                    stats = await DB.get_general_stats() or {}
                    if not isinstance(stats, dict):
                        stats = _row_to_dict(stats) or {}
                except Exception: stats = {}
                try:
                    db_size_kb = float(stats.get('db_size_kb', 0) or 0)
                    if db_size_kb == 0:
                        db_size_kb = await DB.get_db_size_kb()
                except Exception: db_size_kb = 0.0
                if db_size_kb >= 1024 * 1024:
                    size_display = (
                        f"{db_size_kb / (1024 * 1024):.2f} GB")
                elif db_size_kb >= 1024:
                    size_display = f"{db_size_kb / 1024:.2f} MB"
                else: size_display = f"{db_size_kb:.1f} KB"
                text = (await _trans('metrics_title', lang, "📊")
                        + "\n\n"
                        + _fmt(await _trans('stats_users', lang,
                            "👥 {count}"), count=stats.get('users', 0))
                        + "\n"
                        + _fmt(await _trans('stats_channels', lang,
                            "📡 {count}"),
                            count=stats.get('channels', 0))
                        + "\n"
                        + _fmt(await _trans('stats_groups', lang,
                            "👥 {count}"),
                            count=stats.get('groups', 0))
                        + "\n"
                        + _fmt(await _trans('stats_posts', lang,
                            "📝 {count}"), count=stats.get('posts', 0))
                        + "\n"
                        + _fmt(await _trans('stats_published', lang,
                            "✅ {count}"),
                            count=stats.get('published', 0))
                        + "\n"
                        + _fmt(await _trans('stats_invoices', lang,
                            "🧾 {count}"),
                            count=stats.get('invoices', 0))
                        + "\n"
                        + _fmt(await _trans('stats_tickets', lang,
                            "🎫 {count}"),
                            count=stats.get('tickets', 0))
                        + "\n"
                        + _fmt(await _trans('metrics_db_size', lang,
                            "💾 {size}"), size=size_display))
                await safe_edit(query, text,
                                bot=context.bot); return
            if data == CB.ADMIN_UPTIME:
                uptime = (time.monotonic()
                          - context.bot_data.get('start_time',
                                                  time.monotonic()))
                hours, remainder = divmod(uptime, 3600)
                minutes, seconds = divmod(remainder, 60)
                text = _fmt(await _trans('uptime_format', lang,
                    "{h}h {m}m {s}s"), h=int(hours), m=int(minutes),
                    s=int(seconds))
                await safe_edit(query, text,
                                bot=context.bot); return
            if data == CB.ADMIN_TICKETS:
                tickets = await DB.get_tickets()
                if tickets:
                    lines = []
                    for t in tickets[:10]:
                        td = _row_to_dict(t) or {}
                        lines.append(
                            f"• #{_safe_str(td.get('ticket_number'))} - "
                            f"{_safe_str(td.get('user_id'))}: "
                            f"{_safe_str(td.get('message'), '')[:50]}")
                    text = (await _trans('tickets_title', lang, "🎫")
                            + "\n\n" + "\n".join(lines))
                else:
                    text = await _trans('no_tickets', lang, "📭")
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('delete_all_btn', lang, "🗑️"),
                        callback_data=CB.ADMIN_DEL_TICKETS)],
                    [InlineKeyboardButton(
                        KeyboardFactory.get_text("back", lang),
                        callback_data=CB.ADMIN)]])
                await safe_edit(query, text, reply_markup=kb,
                    bot=context.bot); return
            if data == CB.ADMIN_DEL_TICKETS:
                await DB.delete_all_tickets()
                await safe_edit(query,
                    await _trans('tickets_deleted', lang, "✅"),
                    bot=context.bot); return
            if data == CB.ADMIN_PAYMENT_LOGS:
                logs = await DB.fetchall(
                    "SELECT user_id, event_type, created_at "
                    "FROM payment_logs "
                    "ORDER BY id DESC LIMIT 20")
                if logs:
                    lines = []
                    for l in logs:
                        ld = _row_to_dict(l) or {}
                        lines.append(
                            f"• {_safe_str(ld.get('user_id'))} - "
                            f"{_safe_str(ld.get('event_type'))} "
                            f"({_safe_str(ld.get('created_at'))})")
                    text = (await _trans('payment_logs_title', lang,
                                          "💳") + "\n\n"
                            + "\n".join(lines))
                else:
                    text = await _trans('no_data', lang, "📭")
                await safe_edit(query, text,
                                bot=context.bot); return
            if _match_cb(data,
                          getattr(CB, 'ADMIN_SET_UPDATE_CH', None),
                          "admin_set_update_ch"):
                StateManager.set(user_id, UserState.WAIT_UPDATE_CH)
                await safe_edit(query,
                    await _trans('send_update_ch_prompt', lang, "📢"),
                    bot=context.bot); return
            if _match_cb(data,
                          getattr(CB, 'ADMIN_SEND_UPDATE', None),
                          "admin_send_update"):
                try:
                    ch_now = await DB.get_updates_channel()
                except Exception:
                    ch_now = None
                if not ch_now:
                    await safe_edit(query,
                        await _trans('update_channel_not_set', lang,
                                     "📭 لم يتم تعيين قناة تحديثات"),
                        bot=context.bot); return
                StateManager.set(user_id, UserState.WAIT_UPDATE)
                await safe_edit(query,
                    await _trans('send_update_prompt', lang, "📝"),
                    bot=context.bot); return
            if _match_cb(data,
                          getattr(CB, 'ADMIN_SHOW_UPDATE', None),
                          "admin_show_update"):
                ch = await DB.get_updates_channel()
                text = (_fmt(await _trans('update_channel_set', lang,
                    "📢 {ch}"), ch=ch) if ch
                        else await _trans('update_channel_not_set',
                                           lang, "📭"))
                await safe_edit(query, text,
                                bot=context.bot); return
            if data == CB.ADMIN_SET_LOG_CH:
                StateManager.set(user_id, UserState.WAIT_LOG_CH)
                await safe_edit(query,
                    await _trans('send_log_ch_prompt', lang, "📋"),
                    bot=context.bot); return
            if data == CB.ADMIN_LOG_CH:
                ch = await DB.get_log_channel()
                text = (_fmt(await _trans(
                    'log_channel_set_success', lang, "📋 {ch}"),
                    ch=ch) if ch
                        else await _trans('log_channel_not_set',
                                           lang, "📭"))
                await safe_edit(query, text,
                                bot=context.bot); return
            if data == CB.ADMIN_FORCE_SUB:
                sub = await DB.get_force_subscribe_channel()
                status = (await _trans('force_sub_enabled', lang, "✅")
                          if sub else
                          await _trans('force_sub_disabled', lang, "❌"))
                text = _fmt(await _trans('force_sub_status', lang,
                    "🔒 {status}"), status=status)
                if sub:
                    text += "\n" + _fmt(await _trans(
                        'force_sub_channel', lang, "Channel: {ch}"),
                        ch=sub)
                await safe_edit(query, text,
                                bot=context.bot); return
            if data == CB.ADMIN_SET_FORCE:
                StateManager.set(user_id, UserState.WAIT_FORCE)
                await safe_edit(query,
                    await _trans('send_force_ch_prompt', lang, "🔒"),
                    bot=context.bot); return
            if data == "admin_disable_force":
                try:
                    await DB.set_setting(
                        'force_subscribe_channel', '')
                except Exception:
                    try:
                        await DB.execute(
                            "UPDATE settings SET value = '' "
                            "WHERE key = 'force_subscribe_channel'")
                    except Exception: pass
                try: _invalidate_force_sub_cache()
                except Exception: pass
                await safe_edit(query,
                    await _trans('force_disabled_success', lang, "✅"),
                    bot=context.bot); return
            if data == "admin_upload_backup":
                StateManager.set(user_id, UserState.WAIT_BACKUP_FILE)
                await safe_edit(query,
                    await _trans('upload_backup_prompt', lang, "📤"),
                    bot=context.bot); return
            if data == "admin_show_backups":
                await CallbackHandlers._show_restore_backups(
                    update, context, query, user_id, lang); return
            if data == CB.ADMIN_REFRESH_CACHE:
                _invalidate_sec_auth_cache()
                try: await invalidate_user_cache(user_id)
                except Exception: pass
                try: await settings_cache.invalidate_security()
                except Exception: pass
                try: await settings_cache.invalidate_auto_reply()
                except Exception: pass
                if _SECURITY_BRIDGE_AVAILABLE:
                    try: bridge_invalidate_sec_cache(None)
                    except Exception: pass
                try:
                    await _invalidate_message_caches(
                        chat_id=None, reason="admin_refresh_cache")
                except Exception as e:
                    logger.debug(
                        "🧹 PERF-CB: admin refresh: %s", e)
                await safe_edit(query,
                    await _trans('cache_refreshed_admin', lang, "🔄"),
                    bot=context.bot); return
            if data == CB.ADMIN_BANNED_CH:
                banned_channels = await DB.fetchall(
                    "SELECT channel_id, channel_name FROM user_channels "
                    "WHERE banned=1 LIMIT 20")
                if banned_channels:
                    lines = []
                    for c in banned_channels:
                        cd = _row_to_dict(c) or {}
                        lines.append(
                            f"• {_safe_str(cd.get('channel_name'))} "
                            f"({_safe_str(cd.get('channel_id'))})")
                    text = (await _trans(
                        'banned_channels_title', lang, "🚫") + "\n\n"
                            + "\n".join(lines))
                else:
                    text = await _trans('no_data', lang, "📭")
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('activate_all_btn', lang, "✅"),
                        callback_data=CB.ADMIN_ACTIVATE_CH)],
                    [InlineKeyboardButton(
                        KeyboardFactory.get_text("back", lang),
                        callback_data=CB.ADMIN)]])
                await safe_edit(query, text, reply_markup=kb,
                    bot=context.bot); return
            if data == CB.ADMIN_ACTIVATE_CH:
                await DB.execute(
                    "UPDATE user_channels SET banned=0 WHERE banned=1")
                await safe_edit(query,
                    await _trans('channels_activated', lang, "✅"),
                    bot=context.bot); return
            if data == CB.ADMIN_BANNED_GR:
                banned_groups = await DB.fetchall(
                    "SELECT chat_id, chat_name FROM bot_groups "
                    "WHERE banned=1 LIMIT 20")
                if banned_groups:
                    lines = []
                    for g in banned_groups:
                        gd = _row_to_dict(g) or {}
                        lines.append(
                            f"• {_safe_str(gd.get('chat_name'))} "
                            f"({_safe_str(gd.get('chat_id'))})")
                    text = (await _trans(
                        'banned_groups_title', lang, "🚫") + "\n\n"
                            + "\n".join(lines))
                else:
                    text = await _trans('no_data', lang, "📭")
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('unban_all_groups_btn', lang,
                                      "🔓"),
                        callback_data=CB.ADMIN_UNBAN_GR)],
                    [InlineKeyboardButton(
                        KeyboardFactory.get_text("back", lang),
                        callback_data=CB.ADMIN)]])
                await safe_edit(query, text, reply_markup=kb,
                    bot=context.bot); return
            if data == CB.ADMIN_UNBAN_GR:
                await DB.execute(
                    "UPDATE bot_groups SET banned=0 WHERE banned=1")
                await safe_edit(query,
                    await _trans('groups_unbanned', lang, "✅"),
                    bot=context.bot); return
            if data == CB.ADMIN_REPLIES:
                replies = await DB.fetchall(
                    "SELECT keyword FROM auto_replies "
                    "WHERE chat_id=-1 LIMIT 30")
                if replies:
                    lines = []
                    for r in replies:
                        rd = _row_to_dict(r) or {}
                        lines.append(
                            f"• {_safe_str(rd.get('keyword'))}")
                    text = (await _trans(
                        'public_replies_title', lang, "💬") + "\n\n"
                            + "\n".join(lines))
                else:
                    text = await _trans('no_replies', lang, "📭")
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('add_btn', lang, "➕"),
                        callback_data="admin_add_reply"),
                     InlineKeyboardButton(
                        await _trans('remove_btn', lang, "🗑️"),
                        callback_data="admin_del_reply")],
                    [InlineKeyboardButton(
                        await _trans('export_btn', lang, "📤"),
                        callback_data=CB.ADMIN_EXPORT_REPLIES),
                     InlineKeyboardButton(
                        await _trans('import_btn', lang, "📥"),
                        callback_data=CB.ADMIN_IMPORT_REPLIES)],
                    [InlineKeyboardButton(
                        KeyboardFactory.get_text("back", lang),
                        callback_data=CB.ADMIN)]])
                await safe_edit(query, text, reply_markup=kb,
                    bot=context.bot); return
            if data == "admin_add_reply":
                StateManager.set(user_id, UserState.WAIT_KEYWORD)
                context.user_data['auto_chat'] = -1
                await safe_edit(query,
                    await _trans('send_keyword_prompt', lang, "📝"),
                    bot=context.bot); return
            if data == "admin_del_reply":
                StateManager.set(user_id, UserState.WAIT_AUTO_DEL)
                context.user_data['auto_chat'] = -1
                await safe_edit(query,
                    await _trans('send_keyword_delete_prompt', lang,
                                  "🗑️"),
                    bot=context.bot); return
            if data == "admin_list_replies":
                replies = await DB.fetchall(
                    "SELECT keyword FROM auto_replies "
                    "WHERE chat_id=-1 LIMIT 50")
                if replies:
                    lines = []
                    for r in replies:
                        rd = _row_to_dict(r) or {}
                        lines.append(
                            f"• {_safe_str(rd.get('keyword'))}")
                    text = (await _trans(
                        'public_replies_list_title', lang, "📋")
                            + "\n\n" + "\n".join(lines))
                else:
                    text = await _trans('no_replies', lang, "📭")
                kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.ADMIN_REPLIES)]])
                await safe_edit(query, text, reply_markup=kb,
                    bot=context.bot); return
            if data == CB.ADMIN_EXPORT_REPLIES:
                try:
                    file_path = await DB.export_auto_replies_to_file()
                except Exception:
                    file_path = None
                if file_path:
                    try:
                        with open(file_path, 'rb') as f:
                            await context.bot.send_document(
                                chat_id=user_id, document=f,
                                filename=Path(file_path).name)
                    except Exception as e:
                        await safe_send(context.bot, user_id,
                                         f"❌ {e}")
                    finally:
                        try: os.remove(file_path)
                        except OSError: pass
                else:
                    await safe_edit(query,
                        await _trans('no_replies', lang, "📭"),
                        bot=context.bot)
                return
            if data == CB.ADMIN_IMPORT_REPLIES:
                StateManager.set(user_id, UserState.WAIT_IMPORT_FILE)
                await safe_edit(query,
                    await _trans('send_json_prompt', lang, "📤"),
                    bot=context.bot); return
            if data == CB.ADMIN_IMPORT_GITHUB:
                StateManager.set(user_id, UserState.WAIT_GITHUB_URL)
                await safe_edit(query,
                    await _trans('send_url_prompt', lang, "📥"),
                    bot=context.bot); return
            if data == CB.ADMIN_BANNED_WORDS:
                words = await DB.get_banned_words(-1)
                if words:
                    text = (await _trans(
                        'public_banned_words_title_full', lang, "🚫")
                            + "\n\n"
                            + "\n".join(f"• {w}" for w in words[:30]))
                else:
                    text = await _trans('no_data', lang, "📭")
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        await _trans('add_btn', lang, "➕"),
                        callback_data="admin_add_banned"),
                     InlineKeyboardButton(
                        await _trans('remove_btn', lang, "🗑️"),
                        callback_data="admin_rem_banned")],
                    [InlineKeyboardButton(
                        KeyboardFactory.get_text("back", lang),
                        callback_data=CB.ADMIN)]])
                await safe_edit(query, text, reply_markup=kb,
                    bot=context.bot); return
            if data == "admin_add_banned":
                StateManager.set(user_id, UserState.WAIT_GLOBAL_BAN)
                context.user_data['ban_chat'] = -1
                await safe_edit(query,
                    await _trans('send_keyword_prompt', lang, "📝"),
                    bot=context.bot); return
            if data == "admin_rem_banned":
                StateManager.set(user_id, UserState.WAIT_REM_GLOBAL_BAN)
                context.user_data['ban_chat'] = -1
                await safe_edit(query,
                    await _trans('send_keyword_delete_prompt', lang,
                                  "🗑️"),
                    bot=context.bot); return
            if data == "admin_list_banned":
                words = await DB.get_banned_words(-1)
                if words:
                    text = (await _trans(
                        'public_banned_words_list_full', lang, "📋")
                            + "\n\n"
                            + "\n".join(f"• {w}" for w in words))
                else:
                    text = await _trans('no_data', lang, "📭")
                kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.ADMIN_BANNED_WORDS)]])
                await safe_edit(query, text, reply_markup=kb,
                    bot=context.bot); return
            if data in (CB.ADMIN_DECLARE_WINNER,
                        CB.ADMIN_DECLARE_WINNER_SEL):
                contests = await DB.get_active_contests(5)
                if not contests:
                    await safe_edit(query,
                        await _trans('no_active_contests_admin', lang,
                                      "📭"),
                        bot=context.bot); return
                kb = []
                for c in contests:
                    cd = _row_to_dict(c) or {}
                    kb.append([InlineKeyboardButton(
                        f"🏆 {_safe_str(cd.get('title'))[:20]}",
                        callback_data=(
                            f"{CB.DECLARE_WINNER_SEL}:"
                            f"{cd.get('id', 0)}"))])
                kb.append([InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.ADMIN)])
                await safe_edit(query,
                    await _trans('choose_contest', lang, "🏆"),
                    reply_markup=InlineKeyboardMarkup(kb),
                    bot=context.bot); return
            if data == CB.ADMIN_CREATE_CONTEST:
                StateManager.set(user_id, UserState.WAIT_CONTEST_TITLE)
                await safe_edit(query,
                    await _trans('contest_title_prompt', lang, "🏆"),
                    bot=context.bot); return
            if data == CB.ADMIN_DEL_CONTEST:
                contests = await DB.fetchall(
                    "SELECT id, title FROM contests "
                    "WHERE status='active' LIMIT 10")
                if not contests:
                    await safe_edit(query,
                        await _trans('no_contests_admin', lang, "📭"),
                        bot=context.bot); return
                kb = []
                for c in contests:
                    cd = _row_to_dict(c) or {}
                    kb.append([InlineKeyboardButton(
                        f"🗑️ {_safe_str(cd.get('title'))[:20]}",
                        callback_data=(
                            "admin_delete_contest:"
                            f"{cd.get('id', 0)}"))])
                kb.append([InlineKeyboardButton(
                    KeyboardFactory.get_text("back", lang),
                    callback_data=CB.ADMIN)])
                await safe_edit(query,
                    await _trans('choose_contest_delete', lang, "🗑️"),
                    reply_markup=InlineKeyboardMarkup(kb),
                    bot=context.bot); return
            if data.startswith("admin_delete_contest:"):
                contest_id = _coerce_int(data.split(":")[-1])
                if await DB.delete_contest(contest_id, user_id):
                    await safe_edit(query,
                        await _trans('contest_deleted', lang, "✅"),
                        bot=context.bot)
                else:
                    await safe_edit(query,
                        await _trans('contest_deleted_failed', lang,
                                      "❌"),
                        bot=context.bot)
                return
            try:
                logger.debug(
                    f"⚠️ unhandled admin callback | user={user_id} "
                    f"data={data!r}")
            except Exception: pass
            await safe_edit(query,
                await _trans('not_available', lang, "⚠️"),
                bot=context.bot)
        except BadRequest as e:
            if "query is too old" not in str(e).lower():
                logger.error(f"admin error: {e}", exc_info=True)
        except Exception as e:
            logger.error(f"admin error: {e}", exc_info=True)
            try:
                await safe_edit(query,
                    await _trans('error_occurred', lang, "❌"),
                    bot=context.bot)
            except Exception: pass


try:
    _missing_check = []
    for _name in ('_handle_auto_reply', '_handle_schedule',
                  '_handle_advanced_actions', '_handle_contests',
                  '_handle_panel', '_show_admin_channels',
                  '_show_admin_groups', '_show_metrics_dashboard',
                  '_show_admin_update_channel_menu', '_do_backup',
                  '_show_restore_backups', '_show_updates_channel',
                  '_show_channel_list', '_handle_channel_select',
                  '_handle_channel_delete', '_handle_channel_stats',
                  '_user_can_publish'):
        if not hasattr(CallbackHandlers, _name):
            _missing_check.append(_name)
    if _missing_check:
        logger.critical(
            f"🚨 v9.7.32: دوال مفقودة: {_missing_check}")
    else:
        logger.info(
            "🛡️ handlers_callback.py v9.7.32-BOT-KICKED-CLEANUP | "
            "🆕 FIX-KICK-CLEANUP-1: auto-delete posts on Forbidden ✅ | "
            "🆕 _notify_channel_owner_kicked accepts deleted_count | "
            "KEPT v9.7.31: metrics dashboard (3 sources) | "
            "KEPT v9.7.30: FREE-PLAN-BYPASS | "
            "KEPT v9.7.29: backup timeouts | "
            "KEPT v9.7.28: contest_join fix | "
            "KEPT: plan collision fix (price>0) | "
            "max_tasks_per_user=%d",
            _MAX_TASKS_PER_USER)
except Exception as _be:
    logger.debug(f"load beacon: {_be}")