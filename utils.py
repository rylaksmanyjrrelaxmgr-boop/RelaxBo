#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
utils.py - الأدوات المساعدة للبوت (v7.10.29 — WEBHOOK-DEDUP)
=================================================================================
🆕 v7.10.29 (WEBHOOK-DEDUP):
    🔴 FIX-WEBHOOK-DEDUP (CRITICAL):
        المشكلة الجذرية: `webhook_handler` كان ينفّذ:
            data = await request.json()
            await _telegram_app.process_update(...)   # ← يحجب
            return web.Response(status=200, text="OK")  # ← 200 متأخر

        عندما يستغرق handler ثقيل (مثل /audit_full على 53 ملف ×
        93K سطر = 30-60s) أكثر من مهلة Telegram (~60s)، كان Telegram:
            1) يعتبر الطلب فاشلاً → يُعيد إرسال نفس update_id
            2) webhook ينفّذه مرة أخرى (يبدأ audit جديد)
            3) الحلقة تتكرر → عدة تقارير + GIL مشبع + /start لا يستجيب

        الحل (ثلاث طبقات دفاع):
          • Dedup by update_id: OrderedDict مع TTL=180s — أي update_id
            شوهد مؤخراً يُتجاهَل بسرعة (200 فوري بدون تنفيذ).
          • In-flight tracking: dict من update_id → asyncio.Task —
            إن كان نفس update قيد التنفيذ، 200 فوري.
          • Fire-and-forget: نُنشئ task للـ process_update، ثم نُعيد
            200 فوراً (<50ms). Telegram لا يُعيد أبداً.

        الأثر المتوقَّع:
          • /audit_full → تقرير واحد فقط (بدل 3-4 نسخ).
          • /start يستجيب فوراً (لا GIL blocking من webhook).
          • Pool مستقر (لا تراكم process_update tasks).

        ملاحظة: هذا التصحيح يُكمل v7.10.28 (SLOW-QUERIES-FIX) الذي
        عالج pool storm + UPDATE auto_replies.

🆕 v7.10.28 (SLOW-QUERIES-FIX) — محفوظ:
    🟢 FIX-SLOW-POOL-STORM: _get_semaphore_size = 3 دائماً.
    🟢 FIX-SLOW-UPDATE-AR: _increment_usage_async fire-and-forget.

🆕 v7.10.27 (MANAGED-BOTS-READY) — محفوظ.
🆕 v7.10.26 (FIX-METRIC-VISIBILITY) — محفوظ.
🆕 v7.10.25 (REMINDERS-INDEPENDENCE) — محفوظ.
🆕 v7.10.24 (FIX-METRICS-INTEGRATION) — محفوظ.
🆕 v7.10.23 (FIX-PUBLISH-DELAY) — محفوظ.
🆕 v7.10.22 (FIX-SLOWQ) — محفوظ.
🆕 v7.10.21 (FIX-U1/U2/U3) — محفوظ.
🆕 v7.10.20 (BACKUP-BLOCKING-FIX + TIMEOUT-GUARDS) — محفوظ.
🆕 v7.10.19 (FIX-FOLLOWUP-COMPLETE) — محفوظ.
🆕 v7.10.18 (FIX-BUG1-R4) — محفوظ.
=================================================================================
"""

from __future__ import annotations

import asyncio
import re
import json
import time
import html
import logging
import random
import importlib
import threading
import sys
import unicodedata
import itertools
import weakref
from pathlib import Path
from urllib.parse import urlparse
from datetime import datetime, timedelta, timezone
from typing import (
    Optional, List, Dict, Tuple, Any, Union, Callable, Awaitable,
)
from enum import Enum, auto
from collections import OrderedDict, deque, defaultdict
from abc import ABC, abstractmethod
from contextlib import suppress

try:
    import psutil
except ImportError:
    psutil = None

import aiohttp
from telegram import (
    InlineKeyboardMarkup, InlineKeyboardButton,
    ChatPermissions, Update,
)
from telegram.error import (
    BadRequest, TimedOut, RetryAfter, Forbidden, ChatMigrated,
)
from telegram.ext import ContextTypes
from cachetools import TTLCache

import aiohttp.web as web

from config import CONFIG, PATHS
from database import DB
import webhook_inbox
from health_state import is_ready as _is_health_ready

# v5.7.32 SQL_INJECTION_FIX: column/table name validation
import re as _re_sql_fix
_COL_SQL_FIX_RE = _re_sql_fix.compile(r'^[a-zA-Z_][a-zA-Z0-9_]*$')

def _validate_col(name):
    if _COL_SQL_FIX_RE.match(str(name)):
        return name
    raise ValueError("Invalid column/table name: " + repr(name))


logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════════════════
# 🔴 v7.10.23 FIX-PD-1: Event-triggered auto_publish
# ═══════════════════════════════════════════════════════════════════════════
_warmup_bg_tasks: set = set()

_publish_trigger: Optional[asyncio.Event] = None
_publish_trigger_lock = threading.Lock()
_PUBLISH_SIGNAL_TIMEOUT_SECONDS = 15.0
_PUBLISH_AMBIGUOUS_RECHECK_SECONDS = 60.0


def _get_publish_trigger() -> asyncio.Event:
    """Lazy init لـ _publish_trigger — آمن عند الاستيراد."""
    global _publish_trigger
    if _publish_trigger is None:
        with _publish_trigger_lock:
            if _publish_trigger is None:
                _publish_trigger = asyncio.Event()
    return _publish_trigger


def trigger_auto_publish() -> None:
    """
    ⚡ يُطلق إشارة النشر الفوري.

    استخدمها في handlers_channels_posts.py بعد إضافة منشور جديد:

        await DB.add_post(...)
        from utils import trigger_auto_publish
        trigger_auto_publish()

    الأثر:
      • auto_publish يستيقظ فوراً (بدل انتظار 15s timeout).
      • النشر يبدأ خلال ~1-3s (إذا كان الـinterval قد انقضى).
      • غير محجوبة، لا ترمي.

    ⚠️ يجب استدعاؤها من داخل event loop (async context).
    """
    try:
        _get_publish_trigger().set()
        logger.debug("⚡ trigger_auto_publish: signal sent")
    except Exception as e:
        logger.debug("trigger_auto_publish failed: %s", e)


def invalidate_publish_channels_cache(
    reason: str = "schedule_changed",
) -> None:
    """Invalidate cached due channels and wake the automatic publisher."""
    try:
        _channels_publish_cache.clear()
        logger.info(
            "AUTO-PUBLISH-CHANNEL-CACHE-INVALIDATED reason=%s",
            reason,
        )
    except Exception as e:
        logger.warning(
            "AUTO-PUBLISH-CHANNEL-CACHE-INVALIDATION-FAILED reason=%s error=%s",
            reason, e,
        )
    trigger_auto_publish()


def get_publish_trigger_status() -> Dict[str, Any]:
    """🆕 تشخيص — هل الإشارة مُفعَّلة الآن؟"""
    try:
        ev = _publish_trigger
        return {
            "initialized": ev is not None,
            "is_set": bool(ev.is_set()) if ev is not None else False,
            "timeout_sec": _PUBLISH_SIGNAL_TIMEOUT_SECONDS,
        }
    except Exception:
        return {"initialized": False, "is_set": False,
                "timeout_sec": _PUBLISH_SIGNAL_TIMEOUT_SECONDS}


# ═══════════════════════════════════════════════════════════════════════════
# ثوابت عامة
# ═══════════════════════════════════════════════════════════════════════════

_ALLOWED_JSON_HOSTS: frozenset = frozenset({
    "raw.githubusercontent.com",
    "gist.githubusercontent.com",
    "api.github.com",
    "github.com",
})

_FALLBACK_PENALTY_TYPES: frozenset = frozenset({
    "ban", "mute", "kick", "warn", "restrict", "unban",
})

_CAPTION_MEDIA_TYPES: frozenset = frozenset({
    'photo', 'video', 'document', 'audio', 'animation',
})

_TIMEOUT_FAST = {
    "read_timeout": 30.0,
    "write_timeout": 30.0,
    "connect_timeout": 15.0,
    "pool_timeout": 10.0,
}
_TIMEOUT_SLOW = {
    "read_timeout": 60.0,
    "write_timeout": 60.0,
    "connect_timeout": 30.0,
    "pool_timeout": 15.0,
}
_TEXT_LONG_THRESHOLD = 2000

_security_settings_cache: Dict[int, Tuple[float, Dict[str, Any]]] = {}
_SEC_SETTINGS_TTL = 300.0
_SEC_SETTINGS_NEGATIVE_TTL = 30.0
_SEC_SETTINGS_MAX_SIZE = 5000
_SEC_SETTINGS_STALE_MULT = 10.0

_sec_settings_neg_cache: Dict[int, float] = {}
_SEC_SETTINGS_NEG_MAX_SIZE = 5000

_bot_perms_cache: Dict[int, Tuple[float, Dict[str, Any]]] = {}
_BOT_PERMS_TTL = 300.0
_BOT_PERMS_MAX_SIZE = 2000

_BACKUP_TIMEOUT_SECONDS = float(
    getattr(CONFIG, 'BACKUP_TIMEOUT_SECONDS', 300.0)
)

_pg_activity_cache: Tuple[Optional[Dict[str, int]], float] = (None, 0.0)
_PG_ACTIVITY_TTL = 120.0
_PG_ACTIVITY_QUERY_TIMEOUT = 5.0

_ARABIC_TATWEEL = '\u0640'
_HIDDEN_CHARS = (
    '\u200b', '\u200c', '\u200d', '\u200e', '\u200f',
    '\u202a', '\u202b', '\u202c', '\u202d', '\u202e',
    '\u2060', '\u2061', '\u2062', '\u2063', '\u2064', '\ufeff',
)
_HIDDEN_TRANSLATE_TABLE = {ord(c): None for c in _HIDDEN_CHARS}


def _normalize_unicode(text: str) -> str:
    if not text:
        return ""
    try:
        text = unicodedata.normalize('NFKC', text)
    except Exception:
        pass
    text = text.translate(_HIDDEN_TRANSLATE_TABLE)
    if _ARABIC_TATWEEL in text:
        text = text.replace(_ARABIC_TATWEEL, '')
    return text


def _row_to_dict(row: Any) -> Optional[Dict[str, Any]]:
    """🆕 v7.10.13 FIX-C: يحوّل Row إلى dict بأمان."""
    if row is None:
        return None
    if isinstance(row, dict):
        return row
    try:
        return dict(row)
    except (TypeError, ValueError):
        pass
    try:
        return {k: row[k] for k in row.keys()}
    except Exception:
        return None


_AVAILABLE_LANGUAGES: Dict[str, str] = {
    "ar": "العربية 🇸🇦", "en": "English 🇬🇧", "fr": "Français 🇫🇷",
    "tr": "Türkçe 🇹🇷", "zh": "中文 🇨🇳", "ru": "Русский 🇷🇺",
    "de": "Deutsch 🇩🇪", "es": "Español 🇪🇸", "it": "Italiano 🇮🇹",
    "pt": "Português 🇵🇹", "ja": "日本語 🇯🇵", "ko": "한국어 🇰🇷",
    "fa": "فارسی 🇮🇷", "ur": "اردو 🇵🇰", "nl": "Nederlands 🇳🇱",
    "pl": "Polski 🇵🇱", "hi": "हिन्दी 🇮🇳",
}

# ═══════════════════════════════════════════════════════════════════════════
# 0. SmartCache
# ═══════════════════════════════════════════════════════════════════════════

class SmartCache:
    """حماية من deadlock عند إعادة الدخول. 🆕 FIX-SC1: Task كـ key."""
    __slots__ = (
        '_cache', '_ttl_default', '_max_size', '_lock',
        '_stampede_locks', '_inflight_by_task', '_inflight_lock',
    )

    def __init__(self, ttl: int = 60, max_size: int = 5000):
        self._cache: Dict[str, Tuple[Any, float]] = {}
        self._ttl_default = ttl
        self._max_size = max_size
        self._lock = asyncio.Lock()
        self._stampede_locks: Dict[str, asyncio.Lock] = {}
        self._inflight_by_task: Dict[Any, set] = {}
        self._inflight_lock = asyncio.Lock()

    async def get(self, key: str, default=None):
        async with self._lock:
            item = self._cache.get(key)
            if item is None:
                return default
            value, exp = item
            if time.monotonic() > exp:
                del self._cache[key]
                return default
            return value

    async def get_or_set(self, key, loader, ttl=None):
        value = await self.get(key)
        if value is not None:
            return value
        task = asyncio.current_task()
        if task is None:
            return await loader()
        async with self._inflight_lock:
            inflight = self._inflight_by_task.get(task)
            if inflight is not None and key in inflight:
                reentrant = True
            else:
                reentrant = False
                if inflight is None:
                    inflight = set()
                    self._inflight_by_task[task] = inflight
                inflight.add(key)
        if reentrant:
            logger.debug(f"SmartCache: re-entrance for {key} — direct loader")
            return await loader()
        try:
            async with self._lock:
                lock = self._stampede_locks.get(key)
                if lock is None:
                    lock = asyncio.Lock()
                    self._stampede_locks[key] = lock
            async with lock:
                try:
                    value = await self.get(key)
                    if value is not None:
                        return value
                    loaded = await loader()
                    if loaded is not None:
                        await self.set(key, loaded, ttl)
                    return loaded
                finally:
                    async with self._lock:
                        if self._stampede_locks.get(key) is lock:
                            self._stampede_locks.pop(key, None)
        finally:
            async with self._inflight_lock:
                current = self._inflight_by_task.get(task)
                if current is not None:
                    current.discard(key)
                    if not current:
                        self._inflight_by_task.pop(task, None)

    async def set(self, key: str, value, ttl: int = None):
        effective_ttl = ttl if ttl is not None else self._ttl_default
        async with self._lock:
            if len(self._cache) >= self._max_size and key not in self._cache:
                evict_n = self._max_size // 4
                for k in itertools.islice(self._cache.keys(), evict_n):
                    self._cache.pop(k, None)
            self._cache[key] = (value, time.monotonic() + effective_ttl)

    async def delete(self, key: str):
        async with self._lock:
            self._cache.pop(key, None)

    async def delete_prefix(self, prefix: str) -> int:
        async with self._lock:
            keys = [k for k in self._cache if k.startswith(prefix)]
            for k in keys:
                del self._cache[k]
            return len(keys)

    async def delete_suffix(self, suffix: str) -> int:
        async with self._lock:
            keys = [k for k in self._cache if k.endswith(suffix)]
            for k in keys:
                del self._cache[k]
            return len(keys)

    async def clear(self):
        async with self._lock:
            self._cache.clear()

    async def size(self) -> int:
        async with self._lock:
            return len(self._cache)


_auth_cache_smart = SmartCache(ttl=60, max_size=2000)
_auth_neg_cache = SmartCache(ttl=15, max_size=1000)
_security_stats_cache = SmartCache(ttl=300, max_size=500)

# ═══════════════════════════════════════════════════════════════════════════
# 1. TimeUtils
# ═══════════════════════════════════════════════════════════════════════════

class TimeUtils:
    @staticmethod
    def utc_now() -> datetime:
        return datetime.now(timezone.utc).replace(tzinfo=None)

    @staticmethod
    def mecca_now() -> datetime:
        return TimeUtils.utc_now() + timedelta(hours=3)

    @staticmethod
    def utc_iso() -> str:
        return TimeUtils.utc_now().isoformat() + "+00:00"

    @staticmethod
    def mecca_iso() -> str:
        return TimeUtils.mecca_now().isoformat()

    @staticmethod
    def sql_iso() -> str:
        return TimeUtils.utc_now().strftime('%Y-%m-%d %H:%M:%S')

    @staticmethod
    def mecca_to_utc(dt: Optional[datetime]) -> Optional[datetime]:
        return dt - timedelta(hours=3) if dt else None

    @staticmethod
    def utc_to_mecca(dt: Optional[datetime]) -> Optional[datetime]:
        return dt + timedelta(hours=3) if dt else None

    @staticmethod
    def safe_parse_iso(date_str: Optional[str]) -> Optional[datetime]:
        if not date_str:
            return None
        if isinstance(date_str, datetime):
            if date_str.tzinfo is not None:
                return date_str.astimezone(timezone.utc).replace(tzinfo=None)
            return date_str
        try:
            s = date_str.replace("Z", "+00:00") if "Z" in date_str else date_str
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            return dt
        except (ValueError, TypeError):
            pass
        for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
            try:
                return datetime.strptime(date_str, fmt)
            except (ValueError, TypeError):
                continue
        return None

# ═══════════════════════════════════════════════════════════════════════════
# 2. TextUtils
# ═══════════════════════════════════════════════════════════════════════════

class TextUtils:
    @staticmethod
    def contains_link(text: Optional[str]) -> bool:
        if not text:
            return False
        return bool(re.search(
            r'(?:https?://|www\.|t\.me/|telegram\.me/)\S+',
            text, re.IGNORECASE
        ))

    @staticmethod
    def contains_mention(text: Optional[str]) -> bool:
        if not text:
            return False
        return bool(re.search(
            r'(?<![\w.@])@[A-Za-z][A-Za-z0-9_]{3,31}\b', text
        ))

    @staticmethod
    def sanitize(text: str, max_len: int = 4096) -> str:
        if not text:
            return ""
        return _normalize_unicode(text)[:max_len]

    @staticmethod
    def escape_markdown_v2(text: str) -> str:
        if not text:
            return ""
        return re.sub(r'([_*\[\]()~`>#+\-=|{}.!\\\'])', r'\\\1', text)

    @staticmethod
    def escape_html(text: str) -> str:
        if not text:
            return ""
        return html.escape(text)

    @staticmethod
    def escape_html_safe(text: str) -> str:
        if not text:
            return ""
        return (text.replace("&", "&amp;")
                    .replace("<", "&lt;")
                    .replace(">", "&gt;"))

    @staticmethod
    def truncate(text: str, max_len: int = 200) -> str:
        return text[:max_len] + ("..." if len(text) > max_len else "")

# ═══════════════════════════════════════════════════════════════════════════
# 3. RateLimiter
# ═══════════════════════════════════════════════════════════════════════════

class RateLimiter:
    """
    🆕 v5.7.31 FIX-RATELIMITER-RELEASE:
        الإصدار السابق كان معطوباً: استخدم `async with self.semaphore:`
        الذي يُطلق الـ semaphore تلقائياً عند `return` → لم يكن هناك تحكم
        تزامن فعلي. النتيجة: كل الرسائل في chat واحد كانت تتدفق بحرية،
        مسببة ازدحام event loop عندما يصل 100+ رسالة دفعة واحدة.

        الإصلاح: نُمسك الـ semaphore يدوياً (`acquire()` دون `async with`)
        ونُوفّر `release()` فعلي. الـ semaphore يُمسك طوال معالجة الرسالة
        ويُطلق فقط عندما يستدعي المُستدعي `release()`. هذا يضمن أن
        max_concurrent رسالة فقط تُعالج بالتوازي لكل chat_id.

    ضمانات الأمان:
        1. لو فشل token-bucket check نُطلق الـ semaphore فوراً ونعيد المحاولة.
        2. لو حصل CancelledError أثناء انتظار الـ semaphore، الـ asyncio
           يعالجه تلقائياً (Semaphore.acquire يعيد CancelledError نظيف).
        3. الـ release() idempotent — آمن استدعاؤها مرتين.
        4. التوافق مع الكود القديم: المُستدعي `_release_group_limiter`
           يفحص `getattr(limiter, 'release', None)` → سيرى الـ method الآن.
    """

    def __init__(self, max_concurrent: int = 10, max_per_second: int = 30):
        self.semaphore = asyncio.Semaphore(max_concurrent)
        self._last_calls = deque(maxlen=max_per_second * 2)
        self._lock = asyncio.Lock()
        self.max_per_second = max_per_second
        self._base_max = max_per_second
        self._throttle_factor = 1.0
        self._last_429 = 0.0
        self._429_count = 0
        # 🆕 v5.7.31: نتتبّع إن كنّا نمسك الـ semaphore فعلاً.
        self._held = False

    def report_429(self):
        self._429_count += 1
        self._last_429 = time.time()
        self._throttle_factor = min(self._throttle_factor * 1.5, 5.0)
        logger.warning(
            "🚨 RateLimiter: 429 حقيقي — "
            f"throttle_factor={self._throttle_factor:.2f}"
        )

    def report_internal_timeout(self):
        logger.warning(
            "⚠️ RateLimiter internal timeout — throttle_factor محفوظ "
            "(المشكلة داخلية، ليست 429)"
        )

    def _get_effective_rate(self) -> int:
        if time.time() - self._last_429 > 60:
            self._throttle_factor = 1.0
        return max(1, int(self._base_max / self._throttle_factor))

    async def acquire(self, *args, **kwargs):
        """
        🆕 v5.7.31: نُمسك الـ semaphore يدوياً ولا نُطلقه هنا. المُستدعي
        مسؤول عن استدعاء `release()` في `finally`. هذا يضمن أن
        max_concurrent رسالة فقط تُعالج بالتوازي.
        """
        # الخطوة 1: نمسك الـ semaphore (يحجب لو تجاوزنا max_concurrent).
        await self.semaphore.acquire()
        self._held = True
        # الخطوة 2: token-bucket check داخل الـ lock (سريع، <1ms).
        while True:
            wait_time = 0.0
            effective_rate = self._get_effective_rate()
            async with self._lock:
                now = time.time()
                while self._last_calls and now - self._last_calls[0] > 1:
                    self._last_calls.popleft()
                if len(self._last_calls) < effective_rate:
                    self._last_calls.append(now)
                    return  # الـ semaphore ما زال ممسوكاً.
                wait_time = 1 - (now - self._last_calls[0])
            # لو تجاوزنا rate، نُطلق الـ semaphore مؤقتاً أثناء الانتظار
            # حتى لا نحجب رسائل أخرى يمكنها المرور، ثم نعيد المحاولة.
            if wait_time > 0:
                self.semaphore.release()
                self._held = False
                await asyncio.sleep(wait_time)
                await self.semaphore.acquire()
                self._held = True
            else:
                await asyncio.sleep(0.01)

    def release(self):
        """
        🆕 v5.7.31: إطلاق الـ semaphore. idempotent — آمن استدعاؤه
        عدة مرات حتى لو لم يكن ممسوكاً.
        """
        if self._held:
            try:
                self.semaphore.release()
            except ValueError:
                # Semaphore.release() يرفع ValueError لو تجاوزنا
                # العدد الأصلي — يعني الـ _held كان غير متزامن مع الواقع.
                pass
            self._held = False


RATE_LIMITER = RateLimiter(max_concurrent=80, max_per_second=30)
PUBLISH_RATE_LIMITER = RateLimiter(max_concurrent=10, max_per_second=10)

# ═══════════════════════════════════════════════════════════════════════════
# 4. MetricsCollector
# ═══════════════════════════════════════════════════════════════════════════

class MetricsCollector:
    def __init__(self):
        self.api_calls = deque(maxlen=1000)
        self.errors = deque(maxlen=1000)
        self.messages_processed = 0
        self.start_time = time.time()

    def record_api_call(self, method: str, duration: float):
        self.api_calls.append((time.time(), method, duration))

    def record_error(self, error_type: str, context: str = ""):
        self.errors.append((time.time(), error_type, context))

    def get_stats(self) -> dict:
        now = time.time()
        return {
            'api_calls_last_hour': sum(
                1 for t, _, _ in self.api_calls if now - t < 3600),
            'errors_last_hour': sum(
                1 for t, _, _ in self.errors if now - t < 3600),
            'uptime_seconds': int(now - self.start_time),
            'messages_processed': self.messages_processed,
            'total_api_calls': len(self.api_calls),
            'total_errors': len(self.errors),
        }

    def increment_messages(self):
        self.messages_processed += 1


METRICS = MetricsCollector()

# ═══════════════════════════════════════════════════════════════════════════
# 5. AutoReplyCache
# ═══════════════════════════════════════════════════════════════════════════

class AutoReplyCache:
    def __init__(self, maxsize: int = 300, ttl: int = 300):
        self._cache: TTLCache = TTLCache(maxsize=maxsize, ttl=ttl)

    def get(self, key: str):
        return self._cache.get(key)

    def set(self, key: str, value: dict):
        self._cache[key] = value

    def invalidate(self, key: str = None):
        if key:
            self._cache.pop(key, None)
        else:
            self._cache.clear()

    def clear(self):
        self._cache.clear()


_auto_reply_cache = AutoReplyCache(maxsize=300, ttl=300)

# ═══════════════════════════════════════════════════════════════════════════
# 5.1 _COMMON_PHRASES
# ═══════════════════════════════════════════════════════════════════════════

_COMMON_PHRASES: Dict[str, Dict[str, str]] = {
    "ar": {
        "hello": "مرحبا", "hi": "أهلاً", "thanks": "شكراً",
        "thank you": "شكراً لك", "good morning": "صباح الخير",
        "good evening": "مساء الخير", "goodbye": "وداعاً",
        "yes": "نعم", "no": "لا", "please": "من فضلك",
        "sorry": "آسف", "how are you": "كيف حالك؟",
        "i love you": "أحبك", "welcome": "أهلاً وسهلاً",
        "help": "مساعدة", "good night": "تصبح على خير",
        "see you": "أراك لاحقاً", "ok": "حسناً", "okay": "حسناً",
        "great": "رائع", "nice": "جميل", "good": "جيد",
        "bad": "سيء", "what": "ماذا", "why": "لماذا",
        "who": "من", "where": "أين", "when": "متى",
        "how": "كيف", "love": "حب", "friend": "صديق",
        "family": "عائلة",
    },
    "en": {
        "مرحبا": "Hello", "أهلاً": "Hi", "شكراً": "Thanks",
        "شكرا": "Thanks", "صباح الخير": "Good morning",
        "مساء الخير": "Good evening", "وداعاً": "Goodbye",
        "نعم": "Yes", "لا": "No", "من فضلك": "Please",
        "آسف": "Sorry", "كيف حالك": "How are you?",
        "كيف حالك؟": "How are you?", "أحبك": "I love you",
        "أهلاً وسهلاً": "Welcome", "مساعدة": "Help",
        "تصبح على خير": "Good night", "أراك لاحقاً": "See you",
        "حسناً": "Okay", "رائع": "Great", "جميل": "Nice",
        "جيد": "Good", "سيء": "Bad", "ماذا": "What",
        "لماذا": "Why", "من": "Who", "أين": "Where",
        "متى": "When", "كيف": "How", "حب": "Love",
        "صديق": "Friend", "عائلة": "Family",
    },
    "fr": {"hello": "Bonjour", "hi": "Salut", "thanks": "Merci",
           "goodbye": "Au revoir", "yes": "Oui", "no": "Non",
           "please": "S'il vous plaît", "sorry": "Désolé",
           "welcome": "Bienvenue", "help": "Aide",
           "good night": "Bonne nuit", "great": "Génial"},
    "ru": {"hello": "Привет", "hi": "Привет", "thanks": "Спасибо",
           "goodbye": "До свидания", "yes": "Да", "no": "Нет",
           "please": "Пожалуйста", "sorry": "Извините",
           "welcome": "Добро пожаловать", "help": "Помощь",
           "good night": "Спокойной ночи", "great": "Отлично"},
    "tr": {"hello": "Merhaba", "hi": "Selam", "thanks": "Teşekkürler",
           "goodbye": "Hoşçakal", "yes": "Evet", "no": "Hayır",
           "please": "Lütfen", "sorry": "Üzgünüm",
           "welcome": "Hoş geldiniz", "help": "Yardım",
           "good night": "İyi geceler", "great": "Harika"},
    "de": {"hello": "Hallo", "hi": "Hallo", "thanks": "Danke",
           "goodbye": "Tschüss", "yes": "Ja", "no": "Nein",
           "please": "Bitte", "sorry": "Entschuldigung",
           "welcome": "Willkommen", "help": "Hilfe"},
    "es": {"hello": "Hola", "hi": "Hola", "thanks": "Gracias",
           "goodbye": "Adiós", "yes": "Sí", "no": "No",
           "please": "Por favor", "sorry": "Lo siento",
           "welcome": "Bienvenido", "help": "Ayuda"},
    "it": {"hello": "Ciao", "hi": "Ciao", "thanks": "Grazie",
           "goodbye": "Arrivederci", "yes": "Sì", "no": "No",
           "please": "Per favore", "sorry": "Scusa",
           "welcome": "Benvenuto", "help": "Aiuto"},
    "zh": {"hello": "你好", "hi": "嗨", "thanks": "谢谢",
           "goodbye": "再见", "yes": "是", "no": "不",
           "please": "请", "sorry": "对不起",
           "welcome": "欢迎", "help": "帮助"},
    "ja": {"hello": "こんにちは", "hi": "やあ", "thanks": "ありがとう",
           "goodbye": "さようなら", "yes": "はい", "no": "いいえ",
           "please": "お願いします", "sorry": "ごめんなさい",
           "welcome": "ようこそ", "help": "ヘルプ"},
    "ko": {"hello": "안녕하세요", "hi": "안녕", "thanks": "감사합니다",
           "goodbye": "안녕히 가세요", "yes": "네", "no": "아니요",
           "please": "제발", "sorry": "죄송합니다",
           "welcome": "환영합니다", "help": "도움말"},
    "fa": {"hello": "سلام", "hi": "درود", "thanks": "ممنون",
           "goodbye": "خداحافظ", "yes": "بله", "no": "نه",
           "please": "لطفاً", "sorry": "متأسفم",
           "welcome": "خوش آمدید", "help": "کمک"},
    "ur": {"hello": "ہیلو", "hi": "ہائے", "thanks": "شکریہ",
           "goodbye": "خدا حافظ", "yes": "جی ہاں", "no": "نہیں",
           "please": "براہ کرم", "sorry": "معذرت",
           "welcome": "خوش آمدید", "help": "مدد"},
    "nl": {"hello": "Hallo", "hi": "Hoi", "thanks": "Bedankt",
           "goodbye": "Tot ziens", "yes": "Ja", "no": "Nee",
           "please": "Alsjeblieft", "sorry": "Sorry",
           "welcome": "Welkom", "help": "Help"},
    "pl": {"hello": "Cześć", "hi": "Cześć", "thanks": "Dziękuję",
           "goodbye": "Do widzenia", "yes": "Tak", "no": "Nie",
           "please": "Proszę", "sorry": "Przepraszam",
           "welcome": "Witamy", "help": "Pomoc"},
    "hi": {"hello": "नमस्ते", "hi": "हाय", "thanks": "धन्यवाद",
           "goodbye": "अलविदा", "yes": "हाँ", "no": "नहीं",
           "please": "कृपया", "sorry": "क्षमा करें",
           "welcome": "स्वागत है", "help": "मदद"},
    "pt": {"hello": "Olá", "hi": "Oi", "thanks": "Obrigado",
           "goodbye": "Adeus", "yes": "Sim", "no": "Não",
           "please": "Por favor", "sorry": "Desculpa",
           "welcome": "Bem-vindo", "help": "Ajuda"},
}

_ARABIC_TEXT_PATTERN = re.compile(
    r'[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]'
)

# ═══════════════════════════════════════════════════════════════════════════
# 6. TranslationManager
# ═══════════════════════════════════════════════════════════════════════════

class TranslationManager:
    _translations: Dict[str, Dict] = {}
    _locales_dir: str = str(Path(__file__).resolve().parent / "locales")
    _default_lang: str = "ar"
    _load_lock = threading.Lock()
    _phrase_patterns_cache: Dict[str, List[Tuple[re.Pattern, str, str]]] = {}
    _patterns_lock = threading.Lock()

    @classmethod
    def _load_translation_cached(cls, lang: str) -> Dict:
        if lang == 'off':
            lang = cls._default_lang
        with cls._load_lock:
            cached = cls._translations.get(lang)
        if cached is not None:
            return cached
        file_path = Path(cls._locales_dir) / f"{lang}.json"
        loaded: Optional[Dict] = None
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            marker = "🟢 (افتراضي)" if lang == cls._default_lang else ""
            logger.info(
                f"✅ تم تحميل ملف الترجمة {lang}.json: {len(loaded)} مفتاح {marker}")
        except FileNotFoundError:
            if lang == cls._default_lang:
                logger.error(
                    f"❌ ملف اللغة الافتراضية {lang}.json مفقود! "
                    f"تحقق من {file_path}")
            if lang != cls._default_lang:
                return cls._load_translation_cached(cls._default_lang)
            loaded = {}
        except json.JSONDecodeError as e:
            logger.error(f"❌ خطأ JSON في {lang}.json: {e}")
            if lang != cls._default_lang:
                return cls._load_translation_cached(cls._default_lang)
            loaded = {}
        except Exception as e:
            logger.error(f"❌ فشل قراءة {lang}: {e}")
            if lang != cls._default_lang:
                return cls._load_translation_cached(cls._default_lang)
            loaded = {}
        with cls._load_lock:
            existing = cls._translations.get(lang)
            if existing is not None:
                return existing
            cls._translations[lang] = loaded
            return loaded

    @classmethod
    def load_translation(cls, lang: str) -> Dict:
        return cls._load_translation_cached(lang)

    @classmethod
    def preload_all(cls) -> int:
        count = 0
        for lang in cls.get_available_languages():
            try:
                cls._load_translation_cached(lang)
                count += 1
            except Exception as e:
                logger.debug(f"preload {lang}: {e}")
        return count

    @classmethod
    def get_text(cls, lang: str, key: str, **kwargs) -> str:
        translations = cls.load_translation(lang)
        template = translations.get(key)
        if template is None and lang != cls._default_lang:
            template = cls.load_translation(cls._default_lang).get(key)
        if template is None:
            template = key
        if not kwargs:
            return template
        try:
            return template.format_map(kwargs)
        except KeyError:
            return template.format_map(defaultdict(str, kwargs))
        except Exception:
            return template

    @classmethod
    def get_available_languages(cls) -> Dict[str, str]:
        return dict(_AVAILABLE_LANGUAGES)

    @classmethod
    def is_supported(cls, lang: str) -> bool:
        if not lang or lang == 'off':
            return False
        return lang in _AVAILABLE_LANGUAGES

    @classmethod
    def _get_compiled_patterns(cls, lang):
        cached = cls._phrase_patterns_cache.get(lang)
        if cached is not None:
            return cached
        phrases = _COMMON_PHRASES.get(lang, {})
        patterns = []
        for src, dst in phrases.items():
            try:
                p = re.compile(
                    r"(?<!\w)" + re.escape(src) + r"(?!\w)",
                    re.IGNORECASE)
                patterns.append((p, src, dst))
            except re.error:
                continue
        with cls._patterns_lock:
            existing = cls._phrase_patterns_cache.get(lang)
            if existing is not None:
                return existing
            cls._phrase_patterns_cache[lang] = patterns
            return patterns

    @classmethod
    def translate(cls, text: str, target_lang: str) -> Optional[str]:
        if not text or not target_lang:
            return None
        stripped = text.strip()
        if not stripped:
            return None
        normalized = re.sub(r"[!؟?،,.\s]+$", "", stripped).strip().lower()
        if not normalized:
            return None
        phrases = _COMMON_PHRASES.get(target_lang, {})
        if not phrases:
            return None
        if normalized in phrases:
            return phrases[normalized]
        for pattern, _src, dst in cls._get_compiled_patterns(target_lang):
            if pattern.search(stripped):
                return pattern.sub(dst, stripped, count=1)
        return None

    @classmethod
    def detect_arabic(cls, text: str) -> bool:
        if not text:
            return False
        return bool(_ARABIC_TEXT_PATTERN.search(text))

    @classmethod
    def stats(cls) -> Dict[str, Any]:
        return {
            "available_languages": list(_AVAILABLE_LANGUAGES.keys()),
            "loaded_translations": list(cls._translations.keys()),
            "common_phrases_count": {
                lang: len(p) for lang, p in _COMMON_PHRASES.items()},
            "default_lang": cls._default_lang,
        }


async def get_text(lang: str, key: str, **kwargs) -> str:
    return TranslationManager.get_text(lang, key, **kwargs)

# ═══════════════════════════════════════════════════════════════════════════
# 7. UserState + StateManager
# ═══════════════════════════════════════════════════════════════════════════

class UserState(Enum):
    NONE = auto()
    ADDING_POSTS = auto()
    WAIT_CHANNEL = auto()
    WAIT_MIN = auto()
    WAIT_HOUR = auto()
    WAIT_DAY = auto()
    WAIT_PUB_TIME = auto()
    WAIT_ADMIN_ADD = auto()
    WAIT_ADMIN_REM = auto()
    WAIT_BROADCAST = auto()
    WAIT_UPDATE = auto()
    WAIT_UPDATE_CH = auto()
    WAIT_FORCE = auto()
    WAIT_REM_DAYS = auto()
    WAIT_BAN = auto()
    WAIT_MUTE = auto()
    WAIT_WARN = auto()
    WAIT_KICK = auto()
    WAIT_RESTRICT = auto()
    WAIT_UNBAN = auto()
    WAIT_PIN = auto()
    WAIT_GROUP_BAN = auto()
    WAIT_REM_GROUP_BAN = auto()
    WAIT_GLOBAL_BAN = auto()
    WAIT_REM_GLOBAL_BAN = auto()
    WAIT_KEYWORD = auto()
    WAIT_REPLY = auto()
    WAIT_LOG_CH = auto()
    WAIT_CONTEST_TITLE = auto()
    WAIT_CONTEST_DESC = auto()
    WAIT_CONTEST_PRIZE = auto()
    WAIT_CONTEST_DURATION = auto()
    WAIT_CONTEST_TYPE = auto()
    WAIT_CONTEST_QUESTION = auto()
    WAIT_CONTEST_CORRECT_ANSWER = auto()
    WAIT_CONTEST_DATE = auto()
    WAIT_CONTEST_ANSWER = auto()
    WAIT_MAX_LEN = auto()
    WAIT_WARN_COUNT = auto()
    WAIT_AUTO_KEY = auto()
    WAIT_AUTO_REPLY = auto()
    WAIT_AUTO_DEL = auto()
    WAIT_IMPORT_FILE = auto()
    WAIT_GITHUB_URL = auto()
    WAIT_GRANT_FREE = auto()
    WAIT_PENALTY_DURATION = auto()
    WAIT_VIOLATION_STRIKES = auto()
    WAIT_VIOLATION_DURATION = auto()
    SUPPORT_MODE = auto()
    WAIT_REDEEM_GIFT = auto()
    WAIT_ANTIFLOOD_MESSAGES = auto()
    WAIT_ANTIFLOOD_SECONDS = auto()
    WAIT_NIGHT_START = auto()
    WAIT_NIGHT_END = auto()
    WAIT_WELCOME_TEXT = auto()
    WAIT_GOODBYE_TEXT = auto()
    WAIT_SLOW_MODE_SECONDS = auto()
    WAIT_PENALTY_DEFAULT_DURATION = auto()
    WAIT_CONTEST_WINNER = auto()
    WAIT_PENALTY_MUTE_DURATION = auto()
    WAIT_PENALTY_BAN_DURATION = auto()
    WAIT_PENALTY_RESTRICT_DURATION = auto()
    WAIT_MOOD = auto()
    WAIT_RESTORE = auto()
    WAIT_BACKUP_FILE = auto()
    WAIT_BAN_USER_ID = auto()
    WAIT_UNBAN_USER_ID = auto()
    WAIT_REM_LANG = auto()
    WAIT_REPLY_TRIGGER = auto()
    WAIT_REPLY_RESPONSE = auto()
    WAIT_REPLY_ADD = auto()
    WAIT_REPLY_REMOVE = auto()


class StateManager:
    """🆕 v7.10.14 FIX-J: توثيق واضح لدالة is_expired."""
    _cache: TTLCache = TTLCache(maxsize=10000, ttl=300)
    _lock = threading.Lock()

    @classmethod
    def get(cls, user_id: int):
        with cls._lock:
            return cls._cache.get(user_id, UserState.NONE)

    @classmethod
    def set(cls, user_id: int, state) -> None:
        with cls._lock:
            cls._cache[user_id] = state

    @classmethod
    def clear(cls, user_id: int) -> None:
        with cls._lock:
            cls._cache.pop(user_id, None)

    @classmethod
    def is_expired(cls, user_id: int, timeout: int = None) -> bool:
        """🆕 v7.10.14 FIX-J: الـ TTL يُدار بواسطة TTLCache (300s)."""
        with cls._lock:
            return cls._cache.get(user_id) is None

# ═══════════════════════════════════════════════════════════════════════════
# 8. CB — ثوابت الـ callback
# ═══════════════════════════════════════════════════════════════════════════

class CB:
    MAIN = "main"; BACK = "back"; CANCEL = "cancel"; HELP = "help"
    SETTINGS = "settings"; LANGUAGE = "language"; CHECK_SUB = "check_sub"
    CH_ADD = "ch_add"; CH_LIST = "ch_list"; CH_SEL = "ch_sel"
    CH_DEL = "ch_del"; CH_STATS = "ch_stats"
    POST_ADD = "post_add"; POST_PUB = "post_pub"; POST_LIST = "post_list"
    POST_REC = "post_rec"; POST_DEL = "post_del"; POST_CLEAR = "post_clear"
    PUB_ALL = "pub_all"
    GROUPS = "groups"; GRP_SET = "grp_set"
    TOGGLE_AUTO = "toggle_auto"; TOGGLE_REC = "toggle_rec"
    SEC_CLOSE = "sec_close"; SEC_ENABLE_ALL = "sec_enable_all"
    SEC_DISABLE_ALL = "sec_disable_all"; SEC_NSFW = "sec_nsfw"
    SEC_DEL_PEN = "sec_del_pen"; SEC_WARN = "sec_warn"
    SEC_VIOLATION_PENALTIES = "sec_violation_penalties"
    SEC_SET_VIOLATION_STRIKES = "sec_set_violation_strikes"
    SEC_SET_VIOLATION_DURATION = "sec_set_violation_duration"
    SEC_PENALTY_MUTE = "sec_penalty_mute"
    SEC_PENALTY_BAN = "sec_penalty_ban"
    SEC_PENALTY_RESTRICT = "sec_penalty_restrict"
    SEC_ANTIFLOOD_PENALTY = "sec_antiflood_penalty"
    SEC_NIGHT_ACTION = "sec_night_action"
    SEC_AT_CHANNEL = "sec_at_channel"; SEC_TG_SCHEME = "sec_tg_scheme"
    SEC_BUTTON_LINKS = "sec_button_links"; SEC_EMAILS = "sec_emails"
    SEC_PROTECTED_ANY = "sec_protected_any"; SEC_POSTBOT = "sec_postbot"
    BAN_ADD = "ban_add"; BAN_LIST = "ban_list"; BAN_REM = "ban_rem"
    PENALTY = "penalty"; PEN_BAN = "pen_ban"; PEN_MUTE = "pen_mute"
    PEN_KICK = "pen_kick"; PEN_WARN = "pen_warn"
    ADV_ACT = "adv_act"; ACT_BAN = "act_ban"; ACT_MUTE = "act_mute"
    ACT_WARN = "act_warn"; ACT_KICK = "act_kick"
    ACT_RESTRICT = "act_restrict"; ACT_PIN = "act_pin"
    ACT_LOG = "act_log"; ACT_UNBAN = "act_unban"
    PANEL_LOCK = "panel_lock"; PANEL_UNLOCK = "panel_unlock"
    PANEL_CLOSE = "panel_close"
    SUPPORT = "support"; SUPPORT_TICKET = "support_ticket"
    TRIAL = "trial"; SUBSCRIBE = "subscribe"; PLANS = "plans"
    INVOICES = "invoices"; DEVELOPER = "developer"
    REFERRAL = "referral"; REF_CLAIM = "ref_claim"; REF_LIST = "ref_list"
    REMINDER = "reminder"; REM_TOGGLE_SUB = "rem_sub"
    REM_TOGGLE_DAILY = "rem_daily"; REM_TOGGLE_WEEKLY = "rem_weekly"
    REM_SET_DAYS = "rem_days"; REM_LANG = "rem_lang"
    TRANSLATION = "translation"; TRANS_OFF = "trans_off"
    TRANS_SET = "trans_set"
    CONTESTS = "contests"; CONTEST_JOIN = "contest_join"
    CONTEST_WINNERS = "contest_winners"
    DECLARE_WINNER_SEL = "declare_winner_sel"
    SCHED_MIN = "sched_min"; SCHED_HOUR = "sched_hour"
    SCHED_DAY = "sched_day"; SCHED_TIME = "sched_time"
    ADMIN = "admin"; ADMIN_USERS = "admin_users"
    ADMIN_BANNED = "admin_banned"; ADMIN_UNBAN_ALL = "admin_unban_all"
    ADMIN_CHANNELS = "admin_channels"; ADMIN_BANNED_CH = "admin_banned_ch"
    ADMIN_ACTIVATE_CH = "admin_activate_ch"
    ADMIN_GROUPS = "admin_groups"; ADMIN_BANNED_GR = "admin_banned_gr"
    ADMIN_UNBAN_GR = "admin_unban_gr"
    ADMIN_ADD_ADMIN = "admin_add_admin"; ADMIN_REM_ADMIN = "admin_rem_admin"
    ADMIN_LIST_ADMINS = "admin_list_admins"; ADMIN_RAM = "admin_ram"
    ADMIN_STATS = "admin_stats"; ADMIN_METRICS = "admin_metrics"
    ADMIN_UPTIME = "admin_uptime"; ADMIN_BACKUP = "admin_backup"
    ADMIN_RESTORE = "admin_restore"; ADMIN_RESTORE_SEL = "admin_restore_sel"
    ADMIN_SEND_UPDATE = "admin_send_update"
    ADMIN_SET_UPDATE_CH = "admin_set_update_ch"
    ADMIN_SHOW_UPDATE = "admin_show_update"
    ADMIN_FORCE_SUB = "admin_force_sub"; ADMIN_SET_FORCE = "admin_set_force"
    ADMIN_BROADCAST = "admin_broadcast"
    ADMIN_TICKETS = "admin_tickets"; ADMIN_DEL_TICKETS = "admin_del_tickets"
    ADMIN_LOG_CH = "admin_log_ch"; ADMIN_SET_LOG_CH = "admin_set_log_ch"
    ADMIN_REPLIES = "admin_replies"; ADMIN_ADD_REPLY = "admin_add_reply"
    ADMIN_LIST_REPLIES = "admin_list_replies"
    ADMIN_DEL_REPLY = "admin_del_reply"
    ADMIN_BANNED_WORDS = "admin_banned_words"
    ADMIN_ADD_BANNED = "admin_add_banned"
    ADMIN_LIST_BANNED = "admin_list_banned"
    ADMIN_REM_BANNED = "admin_rem_banned"
    ADMIN_CREATE_CONTEST = "admin_create_contest"
    ADMIN_DECLARE_WINNER = "admin_declare_winner"
    ADMIN_DECLARE_WINNER_SEL = "admin_declare_winner_sel"
    ADMIN_DEL_CONTEST = "admin_del_contest"
    ADMIN_EXPORT_REPLIES = "admin_export_replies"
    ADMIN_IMPORT_REPLIES = "admin_import_replies"
    ADMIN_IMPORT_GITHUB = "admin_import_github"
    ADMIN_REFRESH_CACHE = "admin_refresh_cache"
    ADMIN_INVOICES = "admin_invoices"
    ADMIN_PAYMENT_LOGS = "admin_payment_logs"
    ADMIN_GRANT_FREE = "admin_grant_free"
    ADMIN_UPLOAD_BACKUP = "admin_upload_backup"
    ADMIN_DISABLE_FORCE = "admin_disable_force"
    ADMIN_BAN_USER = "admin_ban_user"
    ADMIN_UNBAN_USER = "admin_unban_user"
    AUTO_REPLY_MENU = "auto_reply_menu"
    AUTO_REPLY_TOGGLE = "auto_reply_toggle"
    AUTO_REPLY_ADMINS = "auto_reply_admins"
    AUTO_REPLY_RESET = "auto_reply_reset"
    AUTO_REPLY_STATS = "auto_reply_stats"
    AUTO_REPLY_ADD = "auto_reply_add"
    AUTO_REPLY_DEL = "auto_reply_del"
    AUTO_REPLY_LIST = "auto_reply_list"

# ═══════════════════════════════════════════════════════════════════════════
# 9. KeyboardFactory
# ═══════════════════════════════════════════════════════════════════════════

class KeyboardFactory:
    _configs: Dict[str, Dict] = {}
    _default_lang: str = "ar"
    _config_path_template: str = str(
        Path(__file__).resolve().parent / "buttons_config_{lang}.json")
    _load_lock = threading.Lock()

    _NO_CHAT_ID_BUTTONS = {
        "sec_close", "panel_close", "back", "main", "cancel",
        "help", "settings", "language", "check_sub",
        "toggle_auto", "toggle_rec", "plans", "subscribe",
        "support", "support_ticket", "developer", "trial",
        "contests", "contest_winners", "referral", "ref_claim",
        "ref_list", "reminder", "rem_sub", "rem_daily",
        "rem_weekly", "rem_days", "translation", "trans_off",
        "invoices", "groups", "admin",
        "pub_all", "post_add", "post_pub", "post_list", "post_rec",
        "post_clear", "finish_posts",
        "admin_uptime", "admin_ban_user", "admin_unban_user",
        "admin_users", "admin_banned", "admin_unban_all",
        "admin_channels", "admin_banned_ch", "admin_activate_ch",
        "admin_groups", "admin_banned_gr", "admin_unban_gr",
        "admin_add_admin", "admin_rem_admin", "admin_list_admins",
        "admin_ram", "admin_stats", "admin_metrics",
        "admin_backup", "admin_restore", "admin_restore_sel",
        "admin_show_backups", "admin_upload_backup",
        "admin_send_update", "admin_set_update_ch", "admin_show_update",
        "admin_update_ch_btn", "admin_change_update_ch",
        "admin_remove_update_ch",
        "admin_force_sub", "admin_set_force", "admin_disable_force",
        "admin_broadcast", "admin_tickets", "admin_del_tickets",
        "admin_log_ch", "admin_set_log_ch",
        "admin_replies", "admin_add_reply", "admin_list_replies",
        "admin_del_reply",
        "admin_banned_words", "admin_add_banned",
        "admin_list_banned", "admin_rem_banned",
        "admin_create_contest", "admin_declare_winner",
        "admin_export_replies", "admin_import_replies",
        "admin_import_github",
        "admin_refresh_cache", "admin_invoices", "admin_payment_logs",
        "admin_grant_free", "admin_del_contest",
        "admin_analytics", "admin_declare_winner_sel",
        "growth_30d_btn", "top_channels_btn", "publish_stats_btn",
        "channels_rate_btn", "subscriptions_btn", "pool_live_btn",
        "slow_queries_btn", "export_excel_btn", "refresh_btn",
        "gift_plans", "redeem_gift", "rem_lang",
    }

    _default_texts = {
        "back": "🔙 رجوع", "main": "🌿 الرئيسية", "cancel": "❌ إلغاء",
        "add_group_button": "➕ أضف البوت لمجموعة",
        "security_button": "⚙️ أمان {name}",
        "ch_add": "➕ إضافة قناة", "ch_list": "📡 قنواتي",
        "ch_stats": "📊 إحصائيات", "ch_del": "🗑️ حذف",
        "ch_sel": "📌 اختيار", "sched_btn": "📅 الجدولة",
        "groups": "👥 مجموعاتي",
        "log_channel_btn": "📢 قناة السجل",
        "log_channel_set": "🔗 تعيين قناة السجل",
        "log_channel_remove": "🗑️ إزالة قناة السجل",
        "log_channel_current": "الحالية",
        "log_channel_none": "❌ لا توجد قناة سجل",
        "log_channel_help": "أضف البوت كمشرف ثم أرسل معرّف القناة",
        "log_channel_saved": "✅ تم تعيين قناة السجل",
        "log_channel_removed": "🗑️ تمت الإزالة",
        "log_channel_test": "🧪 رسالة اختبار",
        "log_channel_change": "🔄 تغيير القناة",
        "post_add": "📥 إضافة منشورات", "post_pub": "📤 نشر منشور",
        "post_list": "📋 منشوراتي", "post_rec": "♻️ إعادة التدوير",
        "post_del": "🗑️ حذف منشور", "post_clear": "🧹 مسح الكل",
        "pub_all": "📤 نشر الكل", "finish_posts": "✅ إنهاء",
        "settings": "⚙️ الإعدادات", "toggle_auto": "📤 النشر التلقائي",
        "toggle_rec": "♻️ إعادة التدوير", "plans": "💎 الباقات",
        "subscribe": "💎 اشتراك", "gift_plans": "🎁 شراء كود هدية",
        "redeem_gift": "🎟️ استخدام كود هدية",
        "support": "📞 دعم فني", "support_ticket": "📝 تذكرة دعم",
        "developer": "👨‍💻 المطور", "help": "📚 مساعدة",
        "language": "🌐 اللغة", "trial": "🎁 تجربة مجانية",
        "admin_panel_btn": "👑 لوحة الأدمن",
        "sec_links": "🔗 روابط", "sec_mentions": "👤 منشن",
        "sec_slow": "🐌 بطيء", "sec_slow_mode_seconds": "⏱️ مدة بطيء",
        "sec_flood": "🌊 فيضان", "sec_video": "🎬 فيديو",
        "sec_audio": "🎤 صوت", "sec_anim": "🎞️ متحرك",
        "sec_service": "🗑️ خدمة", "sec_doc": "📄 ملف",
        "sec_sticker": "🖼️ ملصق", "sec_forward": "📨 معاد",
        "sec_poll": "📊 تصويت", "sec_game": "🎮 لعبة",
        "sec_at_channel": "📢 منشن قناة",
        "sec_tg_scheme": "🔗 روابط tg://",
        "sec_button_links": "🔘 أزرار بروابط",
        "sec_emails": "📧 البريد الإلكتروني",
        "sec_protected_any": "🛡️ محمي متعدد",
        "sec_postbot": "🤖 نمط PostBot",
        "sec_voice": "🎤 صوتي", "sec_videonote": "🎥 فيديو نوت",
        "sec_banned_words": "🚫 كلمات محظورة",
        "sec_toggle_banned_words": "✅ تفعيل الحذف / ❌ تعطيل",
        "sec_welcome": "🎯 ترحيب", "sec_welcome_text": "📝 نص ترحيب",
        "sec_goodbye": "👋 وداع", "sec_goodbye_text": "📝 نص وداع",
        "sec_night": "🌙 ليلي",
        "sec_approve_join": "✅ موافقة الانضمام",
        "sec_reject_join": "❌ رفض الانضمام", "sec_nsfw": "🔞 NSFW",
        "sec_maxlen": "📏 الحد الأقصى للطول",
        "sec_warn": "⚠️ تحذيرات",
        "sec_penalty_hub": "⚖️ إدارة العقوبات", "sec_warn_count": "🔢 عدد التحذيرات",
        "sec_warn_penalty": "⚖️ عقوبة التحذير",
        "sec_warn_penalty_duration": "⏱️ مدة عقوبة التحذير",
        "sec_penalty": "⚖️ العقوبات", "sec_del_pen": "⚖️ عقوبة الحذف",
        "sec_adv_act": "🛠️ إجراءات متقدمة",
        "sec_act_log": "📜 السجل", "sec_auto_reply_menu": "📝 الردود",
        "sec_antiflood_settings": "🌊 إعدادات الفيضان",
        "sec_night_settings": "🌙 إعدادات الليل",
        "sec_penalty_durations": "⏳ مدد العقوبات",
        "sec_violation_settings": "⚖️ عقوبات المخالفات",
        "sec_violation_penalties": "🚨 عقوبات المخالفات",
        "sec_activate_all": "✅ تفعيل الكل",
        "sec_deactivate_all": "❌ تعطيل الكل",
        "sec_enable_all": "✅ تفعيل الكل",
        "sec_disable_all": "❌ تعطيل الكل",
        "sec_close": "❌ إغلاق",
        "sec_set_antiflood_messages": "🔢 عدد الرسائل",
        "sec_set_antiflood_seconds": "⏱️ الثواني",
        "sec_set_night_start": "🌙 وقت البدء",
        "sec_set_night_end": "🌙 وقت النهاية",
        "sec_set_violation_strikes": "📊 عدد المخالفات",
        "sec_set_violation_duration": "⏱️ مدة عقوبة المخالفة",
        "sec_antiflood_duration": "⏱️ مدة عقوبة الفيضان",
        "sec_night_duration": "⏱️ مدة إجراء الليل",
        "sec_set_antiflood_penalty": "🚫 نوع عقوبة الفيضان",
        "sec_set_night_action": "🌙 إجراء الليل",
        "sec_penalty_none": "🚫 بدون عقوبة",
        "sec_penalty_ban": "🚫 حظر", "sec_penalty_mute": "🔇 كتم",
        "sec_penalty_kick": "👢 طرد",
        "sec_penalty_restrict": "🔒 تقييد",
        "act_ban": "🚫 حظر", "act_mute": "🔇 كتم",
        "act_warn": "⚠️ تحذير", "act_kick": "👢 طرد",
        "act_restrict": "🔒 تقييد", "act_unban": "🔓 فك حظر",
        "act_pin": "📌 تثبيت", "act_log": "📋 سجل",
        "ban_add": "➕ إضافة كلمة", "ban_list": "📋 قائمة الكلمات",
        "ban_rem": "🗑️ حذف كلمة",
        "pen_ban": "🚫 حظر", "pen_mute": "🔇 كتم",
        "pen_kick": "👢 طرد", "pen_warn": "⚠️ تحذير",
        "auto_reply": "📝 الردود التلقائية",
        "auto_reply_toggle": "🔄 تشغيل/إيقاف",
        "auto_reply_admins": "👤 للمشرفين فقط",
        "auto_reply_add": "➕ إضافة رد",
        "auto_reply_del": "🗑️ حذف رد",
        "auto_reply_list": "📋 قائمة الردود",
        "auto_reply_stats": "📊 إحصائيات",
        "auto_reply_reset": "🗑️ حذف الكل",
        "auto_reply_menu": "📝 الردود التلقائية",
        "panel_lock": "🔒 قفل المجموعة",
        "panel_unlock": "🔓 فتح المجموعة",
        "panel_close": "❌ إغلاق اللوحة",
        "sched_min": "⏱️ بالدقائق", "sched_hour": "🕐 بالساعات",
        "sched_day": "📅 بالأيام", "sched_time": "🕒 وقت محدد",
        "referral": "🔗 الإحالات",
        "ref_claim": "🎁 صرف المكافأة",
        "ref_list": "📋 قائمة المُحالين",
        "reminder": "⏰ التذكيرات",
        "rem_sub": "🔔 تذكير الاشتراك",
        "rem_daily": "📊 التقرير اليومي",
        "rem_weekly": "📈 التقرير الأسبوعي",
        "rem_days": "📅 عدد الأيام", "rem_lang": "🌐 اللغة",
        "translation": "🌐 الترجمة",
        "trans_off": "❌ إيقاف الترجمة",
        "invoices": "🧾 فواتيري", "contests": "🏆 المسابقات",
        "contest_winners": "🏆 الفائزون",
        "contest_join": "✍️ المشاركة",
        "buy_sub_1": "🗓️ يوم واحد", "buy_sub_7": "🗓️ أسبوع",
        "buy_sub_30": "🗓️ شهر", "buy_sub_90": "🗓️ 3 أشهر",
        "buy_sub_365": "🗓️ سنة",
        "admin_analytics": "📊 التحليلات المتقدمة",
        "growth_30d_btn": "📈 نمو المستخدمين",
        "top_channels_btn": "🏆 أفضل 10 قنوات",
        "publish_stats_btn": "📊 متوسط النشر",
        "channels_rate_btn": "🎯 نسبة النجاح",
        "subscriptions_btn": "💎 الاشتراكات",
        "pool_live_btn": "🚀 Pool مباشر",
        "slow_queries_btn": "🐌 استعلامات بطيئة",
        "export_excel_btn": "📤 تصدير Excel",
        "refresh_btn": "🔄 تحديث",
    }

    @classmethod
    def _load_config_for_lang(cls, lang: str) -> Dict:
        if lang == 'off':
            lang = cls._default_lang
        with cls._load_lock:
            cached = cls._configs.get(lang)
        if cached is not None:
            return cached
        file_path = cls._config_path_template.format(lang=lang)
        loaded: Optional[Dict] = None
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                marker = "🟢 (افتراضي)" if lang == cls._default_lang else ""
                logger.info(
                    f"✅ تم تحميل buttons_config_{lang}.json: "
                    f"{len(loaded.get('texts', {}))} مفتاح {marker}")
        except FileNotFoundError:
            if lang == cls._default_lang:
                logger.error(
                    f"❌ ملف الأزرار الافتراضي buttons_config_{lang}.json "
                    f"مفقود! تحقق من {file_path}")
            if lang != cls._default_lang:
                return cls._load_config_for_lang(cls._default_lang)
            loaded = {"texts": cls._default_texts, "menus": {}}
        except json.JSONDecodeError as e:
            logger.error(f"❌ خطأ JSON في buttons_config_{lang}: {e}")
            if lang != cls._default_lang:
                return cls._load_config_for_lang(cls._default_lang)
            loaded = {"texts": cls._default_texts, "menus": {}}
        except Exception as e:
            logger.error(f"❌ خطأ في {lang}: {e}")
            if lang != cls._default_lang:
                return cls._load_config_for_lang(cls._default_lang)
            loaded = {"texts": cls._default_texts, "menus": {}}
        with cls._load_lock:
            existing = cls._configs.get(lang)
            if existing is not None:
                return existing
            cls._configs[lang] = loaded
            return loaded

    @classmethod
    def load_config(cls):
        cls._load_config_for_lang(cls._default_lang)

    @classmethod
    def preload_all(cls) -> int:
        count = 0
        for lang in list(_AVAILABLE_LANGUAGES.keys()):
            try:
                cls._load_config_for_lang(lang)
                count += 1
            except Exception:
                pass
        return count

    @classmethod
    def get_config(cls, lang: str = None) -> Dict:
        if not lang:
            lang = cls._default_lang
        return cls._load_config_for_lang(lang)

    @classmethod
    def get_text(cls, key: str, lang: str = None) -> str:
        config = cls.get_config(lang)
        text = config.get("texts", {}).get(key)
        if text is not None:
            return text
        return cls._default_texts.get(key, key)

    @classmethod
    def get_menu(cls, menu_name: str, lang: str = None):
        config = cls.get_config(lang)
        return config.get("menus", {}).get(menu_name, {}).get("rows", [])

    @classmethod
    def build(cls, menu_name: str, chat_id: int = None,
              extra_data: Dict = None, lang: str = None) -> InlineKeyboardMarkup:
        rows = cls.get_menu(menu_name, lang)
        if not rows:
            default_menus = cls._get_default_menus()
            if menu_name in default_menus:
                rows = default_menus[menu_name]
            else:
                logger.warning(f"⚠️ قائمة الأزرار '{menu_name}' غير معروفة")
                rows = []
        keyboard = []
        for row in rows:
            btn_row = []
            for item in row:
                if item.endswith("_url"):
                    key = item.replace("_url", "")
                    text = cls.get_text(key, lang)
                    url = f"https://t.me/{CONFIG.BOT_USERNAME}?startgroup"
                    btn_row.append(InlineKeyboardButton(text, url=url))
                else:
                    text = cls.get_text(item, lang)
                    callback = item
                    if chat_id and item not in cls._NO_CHAT_ID_BUTTONS:
                        callback = f"{item}:{chat_id}"
                    btn_row.append(
                        InlineKeyboardButton(text, callback_data=callback))
            keyboard.append(btn_row)
        if not keyboard:
            keyboard = [[
                InlineKeyboardButton(
                    cls.get_text("back", lang), callback_data="back")
            ]]
        return InlineKeyboardMarkup(keyboard)

    @classmethod
    def _get_default_menus(cls) -> Dict[str, List[List[str]]]:
        return {
            "main_menu": [
                ["ch_list", "groups"], ["post_add", "post_pub"],
                ["post_list", "post_rec"], ["pub_all"],
                ["plans", "subscribe"], ["gift_plans", "redeem_gift"],
                ["support", "developer"], ["help", "language"],
                ["trial", "contests"], ["settings"],
            ],
            "settings": [
                ["toggle_auto", "toggle_rec"],
                ["translation", "reminder"],
                ["referral", "invoices"], ["back"],
            ],
            "plans": [
                ["buy_sub_1", "buy_sub_7"], ["buy_sub_30", "buy_sub_90"],
                ["buy_sub_365"], ["gift_plans", "redeem_gift"], ["back"],
            ],
            "support": [["support_ticket"], ["back"]],
            "reminder": [
                ["rem_sub", "rem_daily"], ["rem_weekly", "rem_days"],
                ["back"],
            ],
            "translation": [["trans_off"], ["back"]],
            "referral": [["ref_claim", "ref_list"], ["back"]],
            "contests": [["contest_winners"], ["back"]],
            "security": [
                ["sec_links", "sec_mentions", "sec_forward"],
                ["sec_video", "sec_audio", "sec_voice"],
                ["sec_anim", "sec_videonote"],
                ["sec_doc", "sec_sticker", "sec_service"],
                ["sec_poll", "sec_game"],
                ["sec_at_channel", "sec_tg_scheme"],
                ["sec_button_links", "sec_emails"],
                ["sec_protected_any", "sec_postbot"],
                ["sec_flood", "sec_slow", "sec_night"],
                ["sec_slow_mode_seconds"],
                ["sec_welcome", "sec_goodbye"],
                ["sec_welcome_text", "sec_goodbye_text"],
                ["sec_approve_join", "sec_reject_join"],
                ["sec_banned_words", "sec_nsfw"],
                ["sec_maxlen", "sec_warn"],
                ["sec_penalty_hub"],
                ["sec_adv_act", "sec_act_log"],
                ["sec_auto_reply_menu"],
                ["log_channel_btn"],
                ["sec_enable_all", "sec_disable_all"],
                ["sec_close"],
            ],
            "banned_words": [
                ["ban_add", "ban_list"], ["ban_rem"],
                ["sec_toggle_banned_words"], ["back"],
            ],
            "penalty": [
                ["pen_ban", "pen_mute"], ["pen_kick", "pen_warn"],
                ["back"],
            ],
            "advanced_actions": [
                ["act_ban", "act_mute"], ["act_warn", "act_kick"],
                ["act_restrict", "act_unban"], ["act_pin"], ["act_log"],
                ["back"],
            ],
            "auto_reply": [
                ["auto_reply_toggle", "auto_reply_admins"],
                ["auto_reply_add", "auto_reply_del"],
                ["auto_reply_list", "auto_reply_stats"],
                ["auto_reply_reset"], ["back"],
            ],
            "auto_reply_manage": [
                ["auto_reply_toggle", "auto_reply_admins"],
                ["auto_reply_add", "auto_reply_del"],
                ["auto_reply_list", "auto_reply_stats"],
                ["auto_reply_reset"], ["back"],
            ],
            "panel": [["panel_lock", "panel_unlock"], ["panel_close"]],
            "channel_settings": [
                ["sched_min", "sched_hour"],
                ["sched_day", "sched_time"], ["back"],
            ],
            "antiflood_settings": [
                ["sec_set_antiflood_messages", "sec_set_antiflood_seconds"],
                ["sec_set_antiflood_penalty"],
                ["sec_antiflood_duration"], ["back"],
            ],
            "night_settings": [
                ["sec_set_night_start", "sec_set_night_end"],
                ["sec_set_night_action"], ["sec_night_duration"],
                ["back"],
            ],
            "violation_penalties": [
                ["sec_set_violation_strikes", "sec_set_violation_duration"],
                ["back"],
            ],
            "analytics": [
                ["growth_30d_btn", "top_channels_btn"],
                ["publish_stats_btn", "channels_rate_btn"],
                ["subscriptions_btn", "pool_live_btn"],
                ["slow_queries_btn", "export_excel_btn"],
                ["refresh_btn"],
                ["back"],
            ],
            "admin_panel": [
                ["admin_analytics"],
                ["admin_users", "admin_banned"], ["admin_unban_all"],
                ["admin_ban_user", "admin_unban_user"],
                ["admin_channels", "admin_banned_ch"],
                ["admin_activate_ch"],
                ["admin_groups", "admin_banned_gr"],
                ["admin_unban_gr"],
                ["admin_add_admin", "admin_rem_admin"],
                ["admin_list_admins"],
                ["admin_ram", "admin_stats"], ["admin_uptime"],
                ["admin_metrics", "admin_health"],
                ["admin_backup", "admin_restore"],
                ["admin_upload_backup", "admin_show_backups"],
                ["admin_send_update", "admin_set_update_ch"],
                ["admin_show_update"],
                ["admin_force_sub", "admin_set_force"],
                ["admin_disable_force"],
                ["admin_broadcast"],
                ["admin_tickets", "admin_del_tickets"],
                ["admin_log_ch", "admin_set_log_ch"],
                ["admin_replies"],
                ["admin_add_reply", "admin_list_replies"],
                ["admin_del_reply"],
                ["admin_banned_words", "admin_add_banned"],
                ["admin_list_banned", "admin_rem_banned"],
                ["admin_create_contest", "admin_declare_winner"],
                ["admin_export_replies", "admin_import_replies"],
                ["admin_import_github"],
                ["admin_refresh_cache"],
                ["admin_invoices", "admin_payment_logs"],
                ["admin_grant_free"], ["back"],
            ],
            "admin": [
                ["admin_users", "admin_banned"], ["admin_unban_all"],
                ["admin_channels", "admin_groups"],
                ["admin_ban_user", "admin_unban_user"],
                ["admin_grant_free", "admin_add_admin"],
                ["admin_broadcast", "admin_invoices"],
                ["admin_backup", "admin_restore"],
                ["admin_ram", "admin_metrics"], ["admin_health"], ["back"],
            ],
        }

    @classmethod
    def _status_icon(cls, value: bool) -> str:
        return "✅" if value else "❌"

    @classmethod
    def _dot(cls, enabled: bool) -> str:
        return "🟢" if enabled else "🔴"

    @classmethod
    def _fmt_dur(cls, seconds: int, lang: str = 'ar') -> str:
        def T(key, default):
            try:
                text = TranslationManager.get_text(lang, key)
                if text and text != key:
                    return text
            except Exception:
                pass
            return default
        try:
            seconds = int(seconds)
        except (ValueError, TypeError):
            return "—"
        if seconds <= 0:
            return "∞"
        if seconds < 60:
            return f"{seconds}{T('unit_seconds', 'ث')}"
        if seconds < 3600:
            return f"{seconds // 60}{T('unit_minutes', 'د')}"
        if seconds < 86400:
            h = seconds // 3600
            m = (seconds % 3600) // 60
            uh = T('unit_hours', 'س')
            um = T('unit_minutes', 'د')
            return f"{h}{uh}" if m == 0 else f"{h}{uh}{m}{um}"
        if seconds < 2592000:
            return f"{seconds // 86400}{T('unit_days', 'ي')}"
        return f"{seconds // 2592000}{T('unit_months', 'ش')}"

    @classmethod
    async def _get_security_stats(cls, chat_id: int) -> dict:
        cache_key = f"sec_stats_{chat_id}"
        cached = await _security_stats_cache.get(cache_key)
        if cached is not None:
            return cached

        stats = {
            'penalties_today': 0, 'mutes_today': 0, 'bans_today': 0,
            'kicks_today': 0, 'warns_today': 0,
            'photos_deleted': 0, 'videos_deleted': 0,
            'stickers_deleted': 0, 'files_deleted': 0,
            'links_deleted': 0, 'forwards_deleted': 0,
            'active_warnings': 0, 'total_violations': 0,
            'banned_words': 0, 'auto_replies': 0,
        }

        try:
            today_start = datetime.now(timezone.utc).replace(
                hour=0, minute=0, second=0, microsecond=0, tzinfo=None)

            async def safe_fetch(sql, params, default=None):
                try:
                    return await asyncio.wait_for(
                        DB.fetchone(sql, params), timeout=1.5)
                except Exception:
                    return default

            (penalties_row, deleted_row, warns_row,
             words_row, replies_row, viols_row) = await asyncio.gather(
                safe_fetch(
                    "SELECT "
                    "  SUM(CASE WHEN penalty_type='mute' THEN 1 ELSE 0 END) as mutes, "
                    "  SUM(CASE WHEN penalty_type='ban' THEN 1 ELSE 0 END) as bans, "
                    "  SUM(CASE WHEN penalty_type='kick' THEN 1 ELSE 0 END) as kicks, "
                    "  SUM(CASE WHEN penalty_type='warn' THEN 1 ELSE 0 END) as warns, "
                    "  COUNT(*) as total "
                    "FROM user_penalties WHERE chat_id = ? AND created_at >= ?",
                    (chat_id, today_start)),
                safe_fetch(
                    "SELECT "
                    "  SUM(CASE WHEN action LIKE '%photo%' THEN 1 ELSE 0 END) as photos, "
                    "  SUM(CASE WHEN action LIKE '%video%' THEN 1 ELSE 0 END) as videos, "
                    "  SUM(CASE WHEN action LIKE '%sticker%' THEN 1 ELSE 0 END) as stickers, "
                    "  SUM(CASE WHEN action LIKE '%document%' THEN 1 ELSE 0 END) as files, "
                    "  SUM(CASE WHEN action LIKE '%link%' THEN 1 ELSE 0 END) as links, "
                    "  SUM(CASE WHEN action LIKE '%forward%' THEN 1 ELSE 0 END) as forwards "
                    "FROM admin_logs WHERE chat_id = ? AND created_at >= ? "
                    "  AND action LIKE 'violation_%'",
                    (chat_id, today_start)),
                safe_fetch(
                    "SELECT COUNT(*) as cnt FROM user_warnings "
                    "WHERE chat_id = ?", (chat_id,)),
                safe_fetch(
                    "SELECT COUNT(*) as cnt FROM banned_words "
                    "WHERE chat_id = ?", (chat_id,)),
                safe_fetch(
                    "SELECT COUNT(*) as cnt FROM auto_replies "
                    "WHERE chat_id = ? AND is_active = 1", (chat_id,)),
                safe_fetch(
                    "SELECT SUM(violation_count) as total FROM user_violations "
                    "WHERE chat_id = ?", (chat_id,)),
                return_exceptions=True,
            )

            penalties_row = _row_to_dict(penalties_row)
            deleted_row = _row_to_dict(deleted_row)
            warns_row = _row_to_dict(warns_row)
            words_row = _row_to_dict(words_row)
            replies_row = _row_to_dict(replies_row)
            viols_row = _row_to_dict(viols_row)

            if isinstance(penalties_row, dict):
                stats['mutes_today'] = penalties_row.get('mutes', 0) or 0
                stats['bans_today'] = penalties_row.get('bans', 0) or 0
                stats['kicks_today'] = penalties_row.get('kicks', 0) or 0
                stats['warns_today'] = penalties_row.get('warns', 0) or 0
                stats['penalties_today'] = penalties_row.get('total', 0) or 0
            if isinstance(deleted_row, dict):
                stats['photos_deleted'] = deleted_row.get('photos', 0) or 0
                stats['videos_deleted'] = deleted_row.get('videos', 0) or 0
                stats['stickers_deleted'] = deleted_row.get('stickers', 0) or 0
                stats['files_deleted'] = deleted_row.get('files', 0) or 0
                stats['links_deleted'] = deleted_row.get('links', 0) or 0
                stats['forwards_deleted'] = deleted_row.get('forwards', 0) or 0
            if isinstance(warns_row, dict):
                stats['active_warnings'] = warns_row.get('cnt', 0) or 0
            if isinstance(words_row, dict):
                stats['banned_words'] = words_row.get('cnt', 0) or 0
            if isinstance(replies_row, dict):
                stats['auto_replies'] = replies_row.get('cnt', 0) or 0
            if isinstance(viols_row, dict):
                stats['total_violations'] = viols_row.get('total', 0) or 0
        except Exception as e:
            logger.debug(f"_get_security_stats: {e}")

        await _security_stats_cache.set(cache_key, stats, ttl=300)
        return stats

    @classmethod
    def _format_security_text(cls, settings: dict, stats: dict = None,
                              lang: str = 'ar') -> str:
        def T(key, default):
            try:
                text = TranslationManager.get_text(lang, key)
                if text and text != key:
                    return text
            except Exception:
                pass
            return default
        d = cls._dot
        f = lambda s: cls._fmt_dur(s, lang)

        links = d(settings.get('delete_links', 0))
        mentions = d(settings.get('mentions', 0))
        video = d(settings.get('delete_videos', 0))
        audio = d(settings.get('delete_audio', 0))
        stickers = d(settings.get('delete_stickers', 0))
        files = d(settings.get('delete_documents', 0))
        anim = d(settings.get('delete_animation', 0))
        fwd = d(settings.get('delete_forwarded', 0))
        polls = d(settings.get('delete_polls', 0))
        service = d(settings.get('delete_service', 0))
        at_ch = d(settings.get('delete_at_channel', 0))
        tg_sch = d(settings.get('delete_tg_scheme', 1))
        btn_links = d(settings.get('delete_button_links', 1))
        emails = d(settings.get('delete_emails', 0))
        prot_any = d(settings.get('delete_protected_any', 0))
        postbot = d(settings.get('delete_postbot_pattern', 0))
        flood_on = d(settings.get('antiflood_enabled', 0))
        flood_n = settings.get('antiflood_messages', 5)
        flood_s = settings.get('antiflood_seconds', 10)
        night_on = d(settings.get('night_mode_enabled', 0))
        night_a = settings.get('night_mode_start', '—') or '—'
        night_b = settings.get('night_mode_end', '—') or '—'
        maxlen = settings.get('max_message_length', 0) or '∞'
        nsfw = d(settings.get('nsfw_enabled', 0))
        welcome = d(settings.get('welcome_enabled', 0))
        goodbye = d(settings.get('goodbye_enabled', 0))
        approve = d(settings.get('auto_approve_join', 0))
        reject = d(settings.get('auto_reject_join', 0))
        warn = d(settings.get('warn_enabled', 0))
        warn_max = settings.get('max_warnings', 3)
        viol_s = settings.get('violation_strikes', 3)
        viol_d = f(settings.get('violation_duration', 60))
        mute_d = f(settings.get('mute_default_duration', 3600))
        ban_d = f(settings.get('ban_default_duration', 0))
        restrict_d = f(settings.get('restrict_default_duration', 1800))
        warn_pd = f(settings.get('warn_penalty_duration', 3600))
        flood_pd = f(settings.get('antiflood_penalty_duration', 3600))
        night_pd = f(settings.get('night_mode_action_duration', 3600))

        stats_section = ""
        if stats:
            pen = stats.get('penalties_today', 0)
            warns_c = stats.get('active_warnings', 0)
            viols = stats.get('total_violations', 0)
            words = stats.get('banned_words', 0)
            replies = stats.get('auto_replies', 0)
            photos = stats.get('photos_deleted', 0)
            videos = stats.get('videos_deleted', 0)
            sticks = stats.get('stickers_deleted', 0)
            files_del = stats.get('files_deleted', 0)
            links_del = stats.get('links_deleted', 0)
            stats_section = (
                f"\n"
                f"{T('security_stats_section', '📊 <b>الإحصائيات</b>')}\n"
                f"  🚫 {T('security_penalties_short', 'عقوبات')} {pen}"
                f"      ⚠️ {T('security_warns_short', 'تحذيرات')} {warns_c}\n"
                f"  🚨 {T('security_violations_short', 'مخالفات')} {viols}"
                f"      🔒 {T('security_words_short', 'كلمات')} {words}\n"
                f"  💬 {T('security_replies_short', 'ردود')} {replies}\n"
                f"\n"
                f"{T('security_deleted_today_section', '📸 <b>حذف اليوم</b>')}\n"
                f"  🖼️ {T('security_photos_short', 'صور')} {photos}"
                f"      🎬 {T('security_videos_short', 'فيديو')} {videos}\n"
                f"  🖼️ {T('security_stickers_short', 'ملصق')} {sticks}"
                f"      📄 {T('security_files_short', 'ملف')} {files_del}\n"
                f"  🔗 {T('security_links_deleted_short', 'روابط')} {links_del}\n"
            )

        return (
            f"{T('security_title', '🔐 <b>الأمان</b>')}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"\n"
            f"{T('security_delete_section', '🗑️ <b>الحذف التلقائي</b>')}\n"
            f"  🔗 {T('sec_links_short', 'روابط')} {links}"
            f"      👤 {T('sec_mentions_short', 'منشن')} {mentions}\n"
            f"  🎬 {T('sec_video_short', 'فيديو')} {video}"
            f"      🎤 {T('sec_audio_short', 'صوت')} {audio}\n"
            f"  🖼️ {T('sec_sticker_short', 'ملصق')} {stickers}"
            f"      📄 {T('sec_doc_short', 'ملف')} {files}\n"
            f"  🎞️ {T('sec_anim_short', 'متحرك')} {anim}"
            f"      📨 {T('sec_forward_short', 'معاد')} {fwd}\n"
            f"  📊 {T('sec_poll_short', 'تصويت')} {polls}"
            f"      🗑️ {T('sec_service_short', 'خدمة')} {service}\n"
            f"  📢 {T('sec_at_channel_short', 'قناة')} {at_ch}"
            f"      🔗 {T('sec_tg_scheme_short', 'tg://')} {tg_sch}\n"
            f"  📧 {T('sec_email_short', 'بريد')} {emails}"
            f"      🔘 {T('sec_button_link_short', 'أزرار')} {btn_links}\n"
            f"  🛡️ {T('sec_protected_any_short', 'محمي')} {prot_any}"
            f"      🤖 {T('sec_postbot_short', 'PostBot')} {postbot}\n"
            f"\n"
            f"{T('security_advanced_section', '⚙️ <b>الأمان المتقدم</b>')}\n"
            f"  🌊 {T('sec_flood_short', 'فيضان')} {flood_on}"
            f"      ({flood_n}ر / {flood_s}ث)\n"
            f"  🌙 {T('sec_night_short', 'ليلي')} {night_on}"
            f"      ({night_a} ← {night_b})\n"
            f"  📏 {T('sec_maxlen_short', 'طول')} {maxlen}"
            f"      🔞 NSFW {nsfw}\n"
            f"\n"
            f"{T('security_welcome_section', '👋 <b>الترحيب</b>')}\n"
            f"  🎯 {T('sec_welcome_short', 'ترحيب')} {welcome}"
            f"      👋 {T('sec_goodbye_short', 'وداع')} {goodbye}\n"
            f"  ✅ {T('sec_approve_short', 'موافق')} {approve}"
            f"      ❌ {T('sec_reject_short', 'رفض')} {reject}\n"
            f"\n"
            f"{T('security_warnings_section', '⚠️ <b>التحذيرات</b>')}\n"
            f"  ⚠️ {T('security_enabled_short', 'مفعل')} {warn}"
            f"      {T('security_limit_short', 'حد')} {warn_max}\n"
            f"  🚨 {T('security_violations_short', 'مخالفات')} {viol_s}"
            f"      {T('security_duration_short', 'مدة')} {viol_d}\n"
            f"\n"
            f"{T('security_durations_section', '⏱️ <b>مدد العقوبات</b>')}\n"
            f"  🔇 {T('security_mute_short', 'كتم')} {mute_d}"
            f"      🚫 {T('security_ban_short', 'حظر')} {ban_d}\n"
            f"  🔒 {T('security_restrict_short', 'تقييد')} {restrict_d}"
            f"      ⚠️ {T('security_warn_short', 'تحذير')} {warn_pd}\n"
            f"  🌊 {T('sec_flood_short', 'فيضان')} {flood_pd}"
            f"      🌙 {T('sec_night_short', 'ليلي')} {night_pd}\n"
            f"{stats_section}"
            f"\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<i>🟢 مفعّل  •  🔴 معطّل</i>"
        )

# ═══════════════════════════════════════════════════════════════════════════
# 10. كاش الكلمات المحظورة
# ═══════════════════════════════════════════════════════════════════════════

_banned_words_cache: Dict[int, List[str]] = {}
_banned_words_cache_time: Dict[int, float] = {}
_banned_words_locks: Dict[int, asyncio.Lock] = {}
_banned_words_locks_guard = asyncio.Lock()
_BANNED_WORDS_LOCKS_MAX = 1000
_BANNED_WORDS_CACHE_TTL = getattr(CONFIG, 'BANNED_WORDS_CACHE_TTL', 60)
_ENABLE_BANNED_WORDS_CACHE = getattr(CONFIG, 'ENABLE_BANNED_WORDS_CACHE', True)

_global_words_cache: List[str] = []
_global_words_loaded_at: float = 0.0
_global_words_lock: asyncio.Lock = asyncio.Lock()
_GLOBAL_WORDS_TTL = 1800


def _normalize_word(word: Any) -> Optional[str]:
    if not isinstance(word, str):
        return None
    word = word.strip().lower()
    if not word:
        return None
    try:
        word = unicodedata.normalize('NFKC', word)
    except Exception:
        pass
    if _ARABIC_TATWEEL in word:
        word = word.replace(_ARABIC_TATWEEL, '')
    word = re.sub(r'\s+', ' ', word).strip()
    return word if word else None


async def _get_or_create_banned_words_lock(chat_id: int) -> asyncio.Lock:
    async with _banned_words_locks_guard:
        existing = _banned_words_locks.get(chat_id)
        if existing is not None:
            return existing
        if len(_banned_words_locks) >= _BANNED_WORDS_LOCKS_MAX:
            to_remove = [
                cid for cid, lk in _banned_words_locks.items()
                if cid != chat_id and not lk.locked()
            ]
            target = max(1, _BANNED_WORDS_LOCKS_MAX // 4)
            for cid in to_remove[:target]:
                _banned_words_locks.pop(cid, None)
        lock = asyncio.Lock()
        _banned_words_locks[chat_id] = lock
        return lock


async def _get_global_words_cached(*, raise_on_error: bool = False) -> List[str]:
    global _global_words_cache, _global_words_loaded_at
    now = time.time()
    if _global_words_loaded_at > 0 and now - _global_words_loaded_at < _GLOBAL_WORDS_TTL:
        return _global_words_cache
    async with _global_words_lock:
        now = time.time()
        if _global_words_loaded_at > 0 and now - _global_words_loaded_at < _GLOBAL_WORDS_TTL:
            return _global_words_cache
        try:
            raw = await DB.get_banned_words(-1) or []
            normalized = set()
            for w in raw:
                n = _normalize_word(w)
                if n is not None:
                    normalized.add(n)
            _global_words_loaded_at = now
            _global_words_cache = list(normalized)
            return _global_words_cache
        except Exception as e:
            logger.error(f"❌ فشل جلب الكلمات العامة: {e}")
            if raise_on_error:
                raise
            return _global_words_cache or []


async def get_banned_words_cached(
    chat_id: int, *, raise_on_error: bool = False
) -> List[str]:
    if _ENABLE_BANNED_WORDS_CACHE:
        lock = await _get_or_create_banned_words_lock(chat_id)
        async with lock:
            now = time.time()
            if chat_id in _banned_words_cache and \
               (now - _banned_words_cache_time.get(chat_id, 0)) < _BANNED_WORDS_CACHE_TTL:
                return _banned_words_cache[chat_id]
            try:
                local_words = await DB.get_banned_words(chat_id) or []
                if chat_id != -1:
                    global_words = await _get_global_words_cached(raise_on_error=raise_on_error)
                    combined = local_words + global_words
                else:
                    combined = local_words
                normalized_set = set()
                for w in combined:
                    normalized = _normalize_word(w)
                    if normalized is not None:
                        normalized_set.add(normalized)
                words = list(normalized_set)
                _banned_words_cache[chat_id] = words
                _banned_words_cache_time[chat_id] = time.time()
                return words
            except Exception as e:
                logger.error(f"❌ فشل جلب الكلمات المحظورة: {e}")
                if raise_on_error:
                    raise
                return _banned_words_cache.get(chat_id, [])
    else:
        try:
            local_words = await DB.get_banned_words(chat_id) or []
            if chat_id != -1:
                global_words = await _get_global_words_cached(raise_on_error=raise_on_error)
                combined = local_words + global_words
            else:
                combined = local_words
            normalized_set = set()
            for w in combined:
                normalized = _normalize_word(w)
                if normalized is not None:
                    normalized_set.add(normalized)
            return list(normalized_set)
        except Exception as e:
            logger.error(f"❌ فشل جلب الكلمات المحظورة: {e}")
            if raise_on_error:
                raise
            return []


def _clear_db_banned_words_cache(chat_id: int = None) -> None:
    try:
        if hasattr(DB, '_banned_words_cache') and DB._banned_words_cache is not None:
            if chat_id is None or chat_id == -1:
                DB._banned_words_cache.clear()
                if hasattr(DB, '_banned_words_cache_time'):
                    DB._banned_words_cache_time.clear()
                if hasattr(DB, '_global_banned_words_cache'):
                    DB._global_banned_words_cache = []
                if hasattr(DB, '_global_banned_words_loaded'):
                    DB._global_banned_words_loaded = False
            else:
                DB._banned_words_cache.pop(chat_id, None)
                if hasattr(DB, '_banned_words_cache_time'):
                    DB._banned_words_cache_time.pop(chat_id, None)
    except Exception as e:
        logger.debug(f"invalidate DB banned_words cache: {e}")


def invalidate_banned_words_cache(chat_id: int = None) -> None:
    global _global_words_cache, _global_words_loaded_at
    if chat_id is None or chat_id == -1:
        _banned_words_cache.clear()
        _banned_words_cache_time.clear()
        _global_words_cache = []
        _global_words_loaded_at = 0.0
    else:
        _banned_words_cache.pop(chat_id, None)
        _banned_words_cache_time.pop(chat_id, None)
    _clear_db_banned_words_cache(chat_id)


async def invalidate_banned_words_cache_async(chat_id: int = None) -> None:
    global _global_words_cache, _global_words_loaded_at
    if chat_id is None or chat_id == -1:
        async with _global_words_lock:
            _banned_words_cache.clear()
            _banned_words_cache_time.clear()
            _global_words_cache = []
            _global_words_loaded_at = 0.0
    else:
        _banned_words_cache.pop(chat_id, None)
        _banned_words_cache_time.pop(chat_id, None)
    _clear_db_banned_words_cache(chat_id)


async def get_min_publish_interval() -> int:
    val = await DB.get_setting(
        'min_publish_interval', str(CONFIG.MIN_PUBLISH_INTERVAL))
    try:
        return max(1, int(val))
    except (ValueError, TypeError):
        return CONFIG.MIN_PUBLISH_INTERVAL

# ═══════════════════════════════════════════════════════════════════════════
# 11. دوال الصلاحيات
# ═══════════════════════════════════════════════════════════════════════════

async def _do_auth_check(bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        if member.status in ('administrator', 'creator'):
            return True
    except Exception as e:
        logger.debug(f"Telegram API auth check failed: {e}")
    try:
        row = await asyncio.wait_for(
            DB.fetchone("""
                SELECT 1 FROM (
                    SELECT 1 FROM hidden_owner_groups
                        WHERE chat_id=? AND owner_id=?
                    UNION
                    SELECT 1 FROM hidden_admins
                        WHERE chat_id=? AND admin_id=?
                    UNION
                    SELECT 1 FROM anonymous_admins
                        WHERE chat_id=? AND (
                            user_id=?
                            OR (user_id IS NULL AND anonymous_id=?)
                        )
                ) AS x
                LIMIT 1
            """, (chat_id, user_id, chat_id, user_id,
                  chat_id, user_id, user_id)),
            timeout=2.0)
        if row is not None:
            return True
    except asyncio.TimeoutError:
        logger.warning("🐌 _do_auth_check DB timeout 2s (chat=%s user=%s)",
                       chat_id, user_id)
    except Exception as e:
        logger.debug(f"DB auth check failed: {e}")
    return False


async def is_authorized_in_group(bot, chat_id: int, user_id: int) -> bool:
    try:
        primary_id = int(CONFIG.PRIMARY_OWNER_ID)
    except (TypeError, ValueError, AttributeError):
        primary_id = None
    if primary_id is not None and user_id == primary_id:
        return True
    cache_key = f"auth_{chat_id}_{user_id}"
    pos = await _auth_cache_smart.get(cache_key)
    if pos is not None:
        return pos
    neg = await _auth_neg_cache.get(cache_key)
    if neg is not None:
        return neg
    authorized = await _do_auth_check(bot, chat_id, user_id)
    if authorized:
        await _auth_cache_smart.set(cache_key, True, ttl=60)
        await _auth_neg_cache.delete(cache_key)
    else:
        await _auth_neg_cache.set(cache_key, False, ttl=15)
        await _auth_cache_smart.delete(cache_key)
    return authorized


def invalidate_auth_cache(chat_id: int = None, user_id: int = None) -> None:
    """🔴 FIX-2 + v7.10.14 FIX-F: user_id-aware، لا clear() كامل."""
    try:
        if chat_id and user_id:
            key = f"auth_{int(chat_id)}_{int(user_id)}"
            _auth_cache_smart._cache.pop(key, None)
            _auth_neg_cache._cache.pop(key, None)
        elif chat_id:
            cid_prefix = f"auth_{int(chat_id)}_"
            to_del_pos = [k for k in list(_auth_cache_smart._cache)
                          if k.startswith(cid_prefix)]
            for k in to_del_pos:
                _auth_cache_smart._cache.pop(k, None)
            to_del_neg = [k for k in list(_auth_neg_cache._cache)
                          if k.startswith(cid_prefix)]
            for k in to_del_neg:
                _auth_neg_cache._cache.pop(k, None)
        elif user_id:
            suffix = f"_{int(user_id)}"
            to_del_pos = [k for k in list(_auth_cache_smart._cache)
                          if k.startswith("auth_") and k.endswith(suffix)]
            for k in to_del_pos:
                _auth_cache_smart._cache.pop(k, None)
            to_del_neg = [k for k in list(_auth_neg_cache._cache)
                          if k.startswith("auth_") and k.endswith(suffix)]
            for k in to_del_neg:
                _auth_neg_cache._cache.pop(k, None)
        else:
            _auth_cache_smart._cache.clear()
            _auth_neg_cache._cache.clear()
        logger.debug(
            "invalidate_auth_cache(sync): chat=%s user=%s", chat_id, user_id)
    except Exception as e:
        logger.debug("invalidate_auth_cache (sync): %s", e)


async def invalidate_auth_cache_async(chat_id: int = None,
                                      user_id: int = None) -> None:
    """🔴 v7.10.14 FIX-F: دعم user_id وحده بدون مسح كامل الكاش."""
    with suppress(Exception):
        if chat_id and user_id:
            await _auth_cache_smart.delete(f"auth_{chat_id}_{user_id}")
            await _auth_neg_cache.delete(f"auth_{chat_id}_{user_id}")
        elif chat_id:
            await _auth_cache_smart.delete_prefix(f"auth_{chat_id}_")
            await _auth_neg_cache.delete_prefix(f"auth_{chat_id}_")
        elif user_id:
            suffix = f"_{int(user_id)}"
            await _auth_cache_smart.delete_suffix(suffix)
            await _auth_neg_cache.delete_suffix(suffix)
        else:
            await _auth_cache_smart.clear()
            await _auth_neg_cache.clear()


async def check_bot_permissions(bot, chat_id: int) -> dict:
    """🆕 v7.10.18 FIX-BUG2: كاش TTL=300s لتقليل get_chat_member API calls."""
    now = time.monotonic()
    cached = _bot_perms_cache.get(chat_id)
    if cached is not None and now - cached[0] < _BOT_PERMS_TTL:
        return dict(cached[1])
    try:
        me = await bot.get_chat_member(chat_id, bot.id)
        if me.status not in ('administrator', 'creator'):
            result = {'can_act': False, 'reason': 'البوت ليس مشرفاً',
                      'can_pin': False}
        else:
            can_delete = getattr(me, 'can_delete_messages', False)
            can_restrict = getattr(me, 'can_restrict_members', False)
            can_pin = getattr(me, 'can_pin_messages', False)
            if not can_delete or not can_restrict:
                result = {'can_act': False, 'reason': 'صلاحيات ناقصة',
                          'can_pin': False}
            else:
                result = {'can_act': True, 'reason': '', 'can_pin': can_pin}
        if len(_bot_perms_cache) >= _BOT_PERMS_MAX_SIZE and chat_id not in _bot_perms_cache:
            try:
                sorted_items = sorted(
                    _bot_perms_cache.items(),
                    key=lambda kv: kv[1][0])
                to_remove = max(1, len(sorted_items) // 4)
                for k, _ in sorted_items[:to_remove]:
                    _bot_perms_cache.pop(k, None)
            except Exception as _e:
                logger.debug("bot_perms cache prune: %s", _e)
        _bot_perms_cache[chat_id] = (now, result)
        return dict(result)
    except Exception as e:
        return {'can_act': False, 'reason': str(e)[:50], 'can_pin': False}


def invalidate_bot_perms_cache(chat_id: Optional[int] = None) -> None:
    """🆕 v7.10.18 FIX-BUG2: إبطال كاش صلاحيات البوت."""
    if chat_id is None:
        _bot_perms_cache.clear()
    else:
        _bot_perms_cache.pop(chat_id, None)


async def _check_telegram_latency(bot, timeout: float = 10.0) -> float:
    """🆕 TIMEOUT-FIX-7 + 🔴 v7.10.14 FIX-G: PTB-safe fallback."""
    if bot is None:
        return -1.0
    try:
        t0 = time.monotonic()
        try:
            await bot.get_me(read_timeout=timeout)
        except TypeError:
            await bot.get_me()
        return (time.monotonic() - t0) * 1000.0
    except Exception as e:
        logger.debug("Telegram latency check failed: %s", e)
        return -1.0


async def get_telegram_latency_text(bot) -> str:
    latency = await _check_telegram_latency(bot)
    if latency < 0:
        return "🔴 Telegram: <b>فشل الاتصال</b>"
    if latency < 200:
        color = "🟢"
    elif latency < 500:
        color = "🟡"
    else:
        color = "🔴"
    return f"{color} Telegram: <b>{latency:.0f}ms</b>"

# ═══════════════════════════════════════════════════════════════════════════
# 12. إرسال آمن + ChatMigrated
# ═══════════════════════════════════════════════════════════════════════════

_CHAT_MIGRATION_TABLES: Tuple[Tuple[str, str, bool], ...] = (
    ("bot_groups", "chat_id", True),
    ("bot_groups", "log_channel_id", False),
    ("user_groups_link", "chat_id", False),
    ("group_security", "chat_id", True),
    ("user_penalties", "chat_id", False),
    ("user_warnings", "chat_id", False),
    ("user_violations", "chat_id", False),
    ("admin_logs", "chat_id", False),
    ("auto_replies", "chat_id", False),
    ("hidden_owner_groups", "chat_id", False),
    ("hidden_admins", "chat_id", False),
    ("anonymous_admins", "chat_id", False),
    ("banned_words", "chat_id", False),
    ("chat_locks", "chat_id", True),
    ("bot_addition_log", "chat_id", False),
    ("group_admins", "chat_id", False),
    ("group_rules", "chat_id", True),
    ("user_messages", "chat_id", False),
    ("violation_penalties", "chat_id", False),
)


async def _handle_chat_migrated(chat_id: int, new_chat_id: int) -> None:
    try:
        logger.warning(
            "🔄 ChatMigrated: %s → %s — تحديث %d عمود",
            chat_id, new_chat_id, len(_CHAT_MIGRATION_TABLES))
        success_count = 0
        failed: List[str] = []
        for table, column, has_unique in _CHAT_MIGRATION_TABLES:
            if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", table):
                continue
            if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", column):
                continue
            try:
                if has_unique:
                    try:
                        await DB.execute(
                            "DELETE FROM {} WHERE {} = ?".format(_validate_col(table), _validate_col(column)),
                            (new_chat_id,))
                    except Exception as _de:
                        logger.debug(
                            "ChatMigrated pre-delete %s.%s: %s",
                            table, column, _de)
                await DB.execute(
                    "UPDATE {t} SET {c} = ? WHERE {c} = ?".format(t=_validate_col(table), c=_validate_col(column)),
                    (new_chat_id, chat_id))
                success_count += 1
            except Exception as _e:
                err_lower = str(_e).lower()
                if ("no such table" in err_lower
                        or "doesn't exist" in err_lower
                        or "no such column" in err_lower
                        or "unknown column" in err_lower
                        or "undefined column" in err_lower):
                    logger.debug(
                        "ChatMigrated: %s.%s غير موجود",
                        table, column)
                    continue
                failed.append(f"{table}.{column}")
                logger.warning(
                    "⚠️ ChatMigrated: %s.%s فشل: %s",
                    table, column, _e)
        try:
            from cache import groups_cache as _gc
            with suppress(Exception):
                await _gc.invalidate(chat_id)
            with suppress(Exception):
                await _gc.invalidate(new_chat_id)
        except Exception as _e:
            logger.debug("ChatMigrated cache invalidate: %s", _e)
        try:
            invalidate_security_settings_cache(chat_id)
            invalidate_security_settings_cache(new_chat_id)
        except Exception:
            pass
        try:
            invalidate_auth_cache(chat_id)
            invalidate_auth_cache(new_chat_id)
        except Exception:
            pass
        try:
            invalidate_bot_perms_cache(chat_id)
            invalidate_bot_perms_cache(new_chat_id)
        except Exception:
            pass
        if failed:
            logger.error(
                "⚠️ ChatMigrated: %d/%d نجح، %d فشل: %s",
                success_count, len(_CHAT_MIGRATION_TABLES),
                len(failed), failed)
        else:
            logger.info(
                "✅ ChatMigrated: تم تحديث %d عمود", success_count)
    except Exception as e:
        logger.error("ChatMigrated handler: %s", e, exc_info=True)


def _timeouts_for(text_len: int, is_media: bool = False) -> Dict[str, float]:
    if is_media or text_len > _TEXT_LONG_THRESHOLD:
        return dict(_TIMEOUT_SLOW)
    return dict(_TIMEOUT_FAST)


async def _send_media(bot, chat_id, media_type, media_file_id,
                      caption=None, reply_markup=None,
                      parse_mode: str = "HTML",
                      _full_text: Optional[str] = None,
                      **kwargs):
    """إرسال وسائط + نص.
    🔴 v7.10.21 FIX-U1: `_full_text is None` بدل `not _full_text`.
    """
    _reply_to = kwargs.get('reply_to_message_id')
    _full = _full_text if _full_text else (caption or "")

    if (_full_text is None
            and media_type
            and media_type not in _CAPTION_MEDIA_TYPES):
        logger.warning(
            "⚠️ _send_media: media=%s بلا _full_text — "
            "قد يفقد النص الطويل. استخدم safe_send بدل الاستدعاء المباشر.",
            media_type)

    async def _send_followup_text():
        if not _full:
            return
        if media_type in _CAPTION_MEDIA_TYPES:
            if len(_full) <= 1024:
                return
            remaining = _full[1024:]
        else:
            remaining = _full
        if not remaining:
            return

        followup_kwargs: Dict[str, Any] = {}
        if _reply_to is not None:
            followup_kwargs['reply_to_message_id'] = _reply_to
        followup_kwargs['read_timeout'] = _TIMEOUT_SLOW['read_timeout']
        followup_kwargs['write_timeout'] = _TIMEOUT_SLOW['write_timeout']
        followup_kwargs['connect_timeout'] = _TIMEOUT_SLOW['connect_timeout']

        async def _do_send(pm):
            if len(remaining) > 4096:
                for i in range(0, len(remaining), 4096):
                    chunk = remaining[i:i + 4096]
                    await bot.send_message(
                        chat_id, chunk,
                        parse_mode=pm, **followup_kwargs)
                    await asyncio.sleep(0.3)
            else:
                await bot.send_message(
                    chat_id, remaining,
                    parse_mode=pm, **followup_kwargs)

        try:
            await _do_send(parse_mode)
        except BadRequest as _e:
            if ("can't parse entities" in str(_e).lower()
                    or "parse" in str(_e).lower()):
                with suppress(Exception):
                    await _do_send(None)
            else:
                logger.warning("⚠️ follow-up BadRequest: %s", _e)
        except TimedOut as _te:
            logger.warning(
                "⚠️ follow-up TimedOut | chat=%s | len=%d | err=%s",
                chat_id, len(remaining), str(_te)[:80])
            with suppress(Exception):
                await _do_send(None)
        except Exception as _e:
            logger.warning(
                "⚠️ follow-up text فشل | chat=%s | len=%d | err=%s",
                chat_id, len(remaining), str(_e)[:80])

    if media_type == 'photo':
        sent = await bot.send_photo(
            chat_id, media_file_id, caption=caption,
            reply_markup=reply_markup, parse_mode=parse_mode, **kwargs)
        await _send_followup_text()
        return sent
    elif media_type == 'video':
        sent = await bot.send_video(
            chat_id, media_file_id, caption=caption,
            reply_markup=reply_markup, parse_mode=parse_mode, **kwargs)
        await _send_followup_text()
        return sent
    elif media_type == 'document':
        sent = await bot.send_document(
            chat_id, media_file_id, caption=caption,
            reply_markup=reply_markup, parse_mode=parse_mode, **kwargs)
        await _send_followup_text()
        return sent
    elif media_type == 'audio':
        sent = await bot.send_audio(
            chat_id, media_file_id, caption=caption,
            reply_markup=reply_markup, parse_mode=parse_mode, **kwargs)
        await _send_followup_text()
        return sent
    elif media_type == 'voice':
        sent = await bot.send_voice(
            chat_id, media_file_id, reply_markup=reply_markup, **kwargs)
        await _send_followup_text()
        return sent
    elif media_type == 'animation':
        sent = await bot.send_animation(
            chat_id, media_file_id, caption=caption,
            reply_markup=reply_markup, parse_mode=parse_mode, **kwargs)
        await _send_followup_text()
        return sent
    elif media_type == 'sticker':
        sent = await bot.send_sticker(
            chat_id, media_file_id, reply_markup=reply_markup)
        await _send_followup_text()
        return sent
    elif media_type == 'video_note':
        sent = await bot.send_video_note(
            chat_id, media_file_id, reply_markup=reply_markup)
        await _send_followup_text()
        return sent
    else:
        return await bot.send_message(
            chat_id, caption or ".", reply_markup=reply_markup,
            parse_mode=parse_mode, **kwargs)


# 🆕 v5.7.48 FIX-RATELIMITER-LEAK: wrapper يضمن release() دائماً
async def safe_send(bot, chat_id: int, text: str, reply_markup=None,
                    parse_mode: str = "HTML",
                    **kwargs):
    """Wrapper that ensures RATE_LIMITER.release() is always called."""
    _acquired = False
    try:
        await asyncio.wait_for(RATE_LIMITER.acquire(), timeout=5.0)
        _acquired = True
    except asyncio.TimeoutError:
        RATE_LIMITER.report_internal_timeout()
    try:
        return await _safe_send_impl(
            bot, chat_id, text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            **kwargs,
        )
    finally:
        if _acquired:
            RATE_LIMITER.release()


async def _safe_send_impl(bot, chat_id: int, text: str, reply_markup=None,
                    parse_mode: str = "HTML",
                    **kwargs):
    if not text and not any(
        k in kwargs for k in ['photo', 'video', 'document', 'audio',
                              'voice', 'animation', 'sticker', 'video_note']
    ):
        return None
    text = TextUtils.sanitize(text, max_len=4096) if text else ""
    media_type = None
    media_file_id = None
    for mt in ['photo', 'video', 'document', 'audio', 'voice',
               'animation', 'sticker', 'video_note']:
        if mt in kwargs:
            media_type = mt
            media_file_id = kwargs.pop(mt)
            break
    caption_text = text[:1024] if media_type else text

    _text_len = len(text) if text else 0
    _default_timeouts = _timeouts_for(_text_len, bool(media_type))
    for _k, _v in _default_timeouts.items():
        kwargs.setdefault(_k, _v)

    max_attempts = 3
    for attempt in range(max_attempts):
        try:
            if media_type:
                return await _send_media(
                    bot, chat_id, media_type, media_file_id,
                    caption=caption_text or None,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode,
                    _full_text=text,
                    **kwargs)
            else:
                return await bot.send_message(
                    chat_id=chat_id, text=text,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode, **kwargs)
        except ChatMigrated as e:
            new_chat_id = getattr(e, 'new_chat_id', None)
            if new_chat_id:
                try:
                    _mig_task = asyncio.create_task(
                        _handle_chat_migrated(chat_id, new_chat_id))
                except Exception as _te:
                    logger.debug("spawn ChatMigrated: %s", _te)
                    _mig_task = None
                if _mig_task is not None:
                    try:
                        _warmup_bg_tasks.add(_mig_task)
                    except Exception:
                        pass

                    def _log_mig_exc(t):
                        try:
                            _warmup_bg_tasks.discard(t)
                            if not t.cancelled():
                                exc = t.exception()
                                if exc:
                                    logger.error(
                                        "❌ ChatMigrated task: %s",
                                        exc,
                                        exc_info=(
                                            type(exc),
                                            exc,
                                            exc.__traceback__,
                                        ))
                        except Exception:
                            pass
                    try:
                        _mig_task.add_done_callback(_log_mig_exc)
                    except Exception:
                        pass
                logger.info(
                    "🔄 ChatMigrated: %s → %s — إعادة الإرسال",
                    chat_id, new_chat_id)
                try:
                    if media_type:
                        return await _send_media(
                            bot, new_chat_id, media_type, media_file_id,
                            caption=caption_text or None,
                            reply_markup=reply_markup,
                            parse_mode=parse_mode,
                            _full_text=text,
                            **kwargs)
                    else:
                        return await bot.send_message(
                            chat_id=new_chat_id, text=text,
                            reply_markup=reply_markup,
                            parse_mode=parse_mode, **kwargs)
                except Exception as e2:
                    logger.warning("⚠️ ChatMigrated re-send: %s", e2)
                    return None
            else:
                logger.warning("⚠️ ChatMigrated بدون new_chat_id: %s", e)
                return None
        except RetryAfter as e:
            wait = int(getattr(e, 'retry_after', 1)) + 1
            RATE_LIMITER.report_429()
            logger.warning(
                "⏳ RetryAfter %ds (attempt %d/%d) | chat=%s%s",
                wait, attempt + 1, max_attempts, chat_id,
                f" media={media_type}" if media_type else "")
            await asyncio.sleep(wait)
            continue
        except TimedOut as _te:
            _preview = ""
            if text:
                _preview = text[:60].replace("\n", " ")
            _media_info = f" media={media_type}" if media_type else ""
            logger.warning(
                "⚠️ TimedOut (attempt %d/%d) | chat=%s%s | "
                "text_len=%d | preview=%r | err=%s",
                attempt + 1, max_attempts, chat_id,
                _media_info, _text_len, _preview, str(_te)[:80],
            )
            if attempt < max_attempts - 1:
                _delay = 1.0 * (attempt + 1)
                await asyncio.sleep(_delay)
                continue
            logger.error(
                "❌ TimedOut نهائي بعد %d محاولات | chat=%s%s | text_len=%d",
                max_attempts, chat_id, _media_info, _text_len,
            )
            return None
        except Forbidden as e:
            err_lower = str(e).lower()
            if ("bot was blocked" in err_lower or
                    "bot can't initiate" in err_lower or
                    "user is deactivated" in err_lower or
                    "chat not found" in err_lower or
                    "bot was kicked" in err_lower or
                    "user not found" in err_lower or
                    "bot is not a member" in err_lower):
                logger.debug("⏭️ Forbidden دائم: %s (chat=%s)", e, chat_id)
                return None
            logger.warning("⚠️ Forbidden (attempt %d): %s", attempt + 1, e)
            if attempt < max_attempts - 1:
                await asyncio.sleep(1 * (attempt + 1))
                continue
            return None
        except BadRequest as e:
            error_msg = str(e).lower()
            if "can't parse entities" in error_msg or "parse" in error_msg:
                try:
                    if media_type:
                        return await _send_media(
                            bot, chat_id, media_type, media_file_id,
                            caption=caption_text or None,
                            reply_markup=reply_markup,
                            parse_mode=None,
                            _full_text=text,
                            **kwargs)
                    else:
                        return await bot.send_message(
                            chat_id=chat_id, text=text,
                            reply_markup=reply_markup,
                            parse_mode=None, **kwargs)
                except Exception as e2:
                    logger.error("❌ فشل الإرسال النهائي (no-parse): %s", e2)
                    return None
            logger.warning("⚠️ BadRequest (attempt %d): %s", attempt + 1, e)
            return None
        except Exception as e:
            logger.warning("⚠️ فشل الإرسال (attempt %d): %s", attempt + 1, e)
            if attempt < max_attempts - 1:
                await asyncio.sleep(1 * (attempt + 1))
                continue
            return None
    return None


def get_ram_usage() -> dict:
    if psutil is None:
        return {'total': 0, 'used': 0, 'percent': 0}
    try:
        mem = psutil.virtual_memory()
        return {
            'total': round(mem.total / (1024**3), 1),
            'used': round(mem.used / (1024**3), 1),
            'percent': mem.percent
        }
    except Exception as e:
        logger.error("❌ فشل جلب الرام: %s", e)
        return {'total': 0, 'used': 0, 'percent': 0}

# ═══════════════════════════════════════════════════════════════════════════
# 13. دوال حظر/فك حظر
# ═══════════════════════════════════════════════════════════════════════════

async def ban_user_by_id(user_id: int) -> Tuple[bool, str]:
    try:
        try:
            if CONFIG.is_developer(user_id):
                return False, "لا يمكنك حظر مطور آخر!"
        except Exception:
            pass
        default_lang = getattr(CONFIG, 'DEFAULT_LANG', 'ar')
        row = await DB.fetchone(
            "SELECT user_id FROM users WHERE user_id=?", (user_id,))
        if row:
            await DB.execute(
                "UPDATE users SET banned=1 WHERE user_id=?", (user_id,))
        else:
            try:
                await DB.execute(
                    "INSERT INTO users (user_id, banned, language, created_at) "
                    "VALUES (?, 1, ?, ?)",
                    (user_id, default_lang, TimeUtils.utc_now()))
            except Exception:
                await DB.execute(
                    "INSERT INTO users (user_id, banned, language) "
                    "VALUES (?, 1, ?)",
                    (user_id, default_lang))
        with suppress(Exception):
            from cache import invalidate_user_cache as _iuc
            await _iuc(user_id)
        with suppress(Exception):
            await invalidate_auth_cache_async(user_id=user_id)
        return True, f"✅ تم حظر المستخدم: {user_id}"
    except Exception as e:
        logger.error("❌ ban_user_by_id(%s): %s", user_id, e, exc_info=True)
        return False, f"❌ فشل الحظر: {str(e)[:100]}"


async def unban_user_by_id(user_id: int) -> Tuple[bool, str]:
    try:
        row = await DB.fetchone(
            "SELECT user_id FROM users WHERE user_id=?", (user_id,))
        if not row:
            return False, f"⚠️ المستخدم {user_id} غير موجود"
        await DB.execute(
            "UPDATE users SET banned=0 WHERE user_id=?", (user_id,))
        with suppress(Exception):
            from cache import invalidate_user_cache as _iuc
            await _iuc(user_id)
        with suppress(Exception):
            await invalidate_auth_cache_async(user_id=user_id)
        return True, f"✅ تم فك حظر المستخدم: {user_id}"
    except Exception as e:
        logger.error("❌ unban_user_by_id(%s): %s", user_id, e, exc_info=True)
        return False, f"❌ فشل فك الحظر: {str(e)[:100]}"

# ═══════════════════════════════════════════════════════════════════════════
# 14. نظام العقوبات
# ═══════════════════════════════════════════════════════════════════════════

class PenaltyStrategy(ABC):
    @abstractmethod
    async def apply(self, bot, chat_id: int, user_id: int,
                    **kwargs) -> Tuple[bool, str]:
        pass


class PenaltyRejected(Exception):
    """Telegram definitively rejected the penalty request; safe to release claim."""


class PenaltyOutcomeUnknown(Exception):
    """The remote penalty may have been applied; do not retry blindly."""


class BanPenalty(PenaltyStrategy):
    async def apply(self, bot, chat_id, user_id, **kwargs):
        if user_id == bot.id:
            raise PenaltyRejected("cannot ban the bot")
        duration = kwargs.get('duration', 0)
        until_date = (TimeUtils.utc_now() + timedelta(seconds=duration)
                      if duration > 0 else None)
        try:
            await bot.ban_chat_member(chat_id, user_id, until_date=until_date)
            return True, "✅ تم الحظر"
        except (BadRequest, Forbidden, RetryAfter, ChatMigrated) as e:
            raise PenaltyRejected(str(e)[:100]) from e
        except asyncio.CancelledError:
            raise
        except Exception as e:
            raise PenaltyOutcomeUnknown(
                f"ban outcome unknown: {str(e)[:100]}") from e


class MutePenalty(PenaltyStrategy):
    async def apply(self, bot, chat_id, user_id, **kwargs):
        if user_id == bot.id:
            raise PenaltyRejected("cannot mute the bot")
        duration = kwargs.get('duration', 60)
        until_date = (TimeUtils.utc_now() + timedelta(seconds=duration)
                      if duration > 0 else None)
        permissions = ChatPermissions(
            can_send_messages=False, can_send_audios=False,
            can_send_documents=False, can_send_photos=False,
            can_send_videos=False, can_send_video_notes=False,
            can_send_voice_notes=False, can_send_polls=False,
            can_send_other_messages=False, can_add_web_page_previews=False,
            can_change_info=False, can_invite_users=True,
            can_pin_messages=False)
        try:
            await bot.restrict_chat_member(
                chat_id, user_id, permissions, until_date=until_date)
            return True, "✅ تم الكتم"
        except (BadRequest, Forbidden, RetryAfter, ChatMigrated) as e:
            raise PenaltyRejected(str(e)[:100]) from e
        except asyncio.CancelledError:
            raise
        except Exception as e:
            raise PenaltyOutcomeUnknown(
                f"mute outcome unknown: {str(e)[:100]}") from e


class KickPenalty(PenaltyStrategy):
    async def apply(self, bot, chat_id, user_id, **kwargs):
        if user_id == bot.id:
            raise PenaltyRejected("cannot kick the bot")
        try:
            await bot.ban_chat_member(chat_id, user_id)
        except (BadRequest, Forbidden, RetryAfter, ChatMigrated) as e:
            raise PenaltyRejected(str(e)[:100]) from e
        except asyncio.CancelledError:
            raise
        except Exception as e:
            raise PenaltyOutcomeUnknown(
                f"kick ban outcome unknown: {str(e)[:100]}") from e
        # The ban is confirmed. Any unban failure leaves a partial operation:
        # the member may still be banned, even if Telegram rejected the unban.
        try:
            await bot.unban_chat_member(chat_id, user_id)
            return True, "✅ تم الطرد"
        except asyncio.CancelledError:
            raise
        except Exception as e:
            raise PenaltyOutcomeUnknown(
                f"kick partially applied; unban failed: {str(e)[:100]}") from e


class WarnPenalty(PenaltyStrategy):
    async def apply(self, bot, chat_id, user_id, **kwargs):
        if user_id == bot.id:
            raise PenaltyRejected("cannot warn the bot")
        try:
            w = await DB.add_user_warning(user_id, chat_id)
            return True, f"⚠️ تحذير {w}"
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # A DB connection can fail after the warning was committed.
            raise PenaltyOutcomeUnknown(
                f"warning outcome unknown: {str(e)[:100]}") from e


class RestrictPenalty(PenaltyStrategy):
    async def apply(self, bot, chat_id, user_id, **kwargs):
        if user_id == bot.id:
            raise PenaltyRejected("cannot restrict the bot")
        duration = kwargs.get('duration', 0)
        until_date = (TimeUtils.utc_now() + timedelta(seconds=duration)
                      if duration > 0 else None)
        permissions = ChatPermissions(
            can_send_messages=True, can_send_audios=False,
            can_send_documents=False, can_send_photos=False,
            can_send_videos=False, can_send_video_notes=False,
            can_send_voice_notes=False, can_send_polls=False,
            can_send_other_messages=False, can_add_web_page_previews=False,
            can_change_info=False, can_invite_users=True,
            can_pin_messages=False)
        try:
            await bot.restrict_chat_member(
                chat_id, user_id, permissions, until_date=until_date)
            return True, "✅ تم التقييد"
        except (BadRequest, Forbidden, RetryAfter, ChatMigrated) as e:
            raise PenaltyRejected(str(e)[:100]) from e
        except asyncio.CancelledError:
            raise
        except Exception as e:
            raise PenaltyOutcomeUnknown(
                f"restrict outcome unknown: {str(e)[:100]}") from e


class UnbanPenalty(PenaltyStrategy):
    async def apply(self, bot, chat_id, user_id, **kwargs):
        try:
            await bot.unban_chat_member(chat_id, user_id)
            return True, "✅ تم إلغاء الحظر"
        except (BadRequest, Forbidden, RetryAfter, ChatMigrated) as e:
            raise PenaltyRejected(str(e)[:100]) from e
        except asyncio.CancelledError:
            raise
        except Exception as e:
            raise PenaltyOutcomeUnknown(
                f"unban outcome unknown: {str(e)[:100]}") from e


class PenaltyFactory:
    _strategies: Dict[str, PenaltyStrategy] = {
        'ban': BanPenalty(), 'mute': MutePenalty(),
        'kick': KickPenalty(), 'warn': WarnPenalty(),
        'restrict': RestrictPenalty(), 'unban': UnbanPenalty(),
    }

    @classmethod
    def get_strategy(cls, penalty_type: str) -> Optional[PenaltyStrategy]:
        return cls._strategies.get(penalty_type)


_PENALTY_I18N: Dict[str, Dict[str, str]] = {
    "ar": {
        "ban": "🚫 حظر", "mute": "🔇 كتم", "kick": "👢 طرد",
        "restrict": "🔒 تقييد", "warn": "⚠️ تحذير",
        "unban": "🔓 فك حظر", "none": "بدون", "permanent": "دائم",
        "duration_seconds": "{n} ثانية",
        "duration_minutes": "{n} دقيقة",
        "duration_hours": "{n} ساعة",
        "duration_days": "{n} يوم",
        "success_ban": "✅ تم حظر المستخدم {name}",
        "success_mute": "✅ تم كتم المستخدم {name}",
        "success_kick": "✅ تم طرد المستخدم {name}",
        "success_restrict": "✅ تم تقييد المستخدم {name}",
        "success_warn": "⚠️ تم تحذير المستخدم {name}",
        "success_unban": "✅ تم فك الحظر عن المستخدم {name}",
        "fail_ban": "❌ فشل الحظر",
        "fail_mute": "❌ فشل الكتم",
        "fail_kick": "❌ فشل الطرد",
        "fail_restrict": "❌ فشل التقييد",
        "fail_warn": "❌ فشل التحذير",
        "fail_unban": "❌ فشل فك الحظر",
        "cannot_penalize_bot": "❌ لا يمكن معاقبة البوت نفسه",
        "cannot_penalize_admin": "❌ لا يمكن معاقبة مشرف",
        "cannot_penalize_dev": "❌ لا يمكن معاقبة مطور/مالك البوت",
        "unknown_penalty": "❌ نوع عقوبة غير معروف: {ptype}",
    },
    "en": {
        "ban": "🚫 Ban", "mute": "🔇 Mute", "kick": "👢 Kick",
        "restrict": "🔒 Restrict", "warn": "⚠️ Warn",
        "unban": "🔓 Unban", "none": "None", "permanent": "Permanent",
        "duration_seconds": "{n}s",
        "duration_minutes": "{n}m",
        "duration_hours": "{n}h",
        "duration_days": "{n}d",
        "success_ban": "✅ User {name} banned",
        "success_mute": "✅ User {name} muted",
        "success_kick": "✅ User {name} kicked",
        "success_restrict": "✅ User {name} restricted",
        "success_warn": "⚠️ User {name} warned",
        "success_unban": "✅ User {name} unbanned",
        "fail_ban": "❌ Ban failed",
        "fail_mute": "❌ Mute failed",
        "fail_kick": "❌ Kick failed",
        "fail_restrict": "❌ Restrict failed",
        "fail_warn": "❌ Warn failed",
        "fail_unban": "❌ Unban failed",
        "cannot_penalize_bot": "❌ Cannot penalize the bot",
        "cannot_penalize_admin": "❌ Cannot penalize an admin",
        "cannot_penalize_dev": "❌ Cannot penalize bot developer/owner",
        "unknown_penalty": "❌ Unknown penalty: {ptype}",
    },
}


def _penalty_t(lang: str, key: str, **kwargs) -> str:
    try:
        pack = _PENALTY_I18N.get(lang) or _PENALTY_I18N.get("ar") or {}
        template = pack.get(key)
        if template is None:
            template = (_PENALTY_I18N.get("en") or {}).get(key, key)
        if kwargs:
            try:
                return template.format(**kwargs)
            except (KeyError, IndexError):
                return template
        return template
    except Exception:
        return key


def _format_duration(seconds, lang: str = "ar") -> str:
    try:
        seconds = int(seconds or 0)
    except (TypeError, ValueError):
        seconds = 0
    if seconds <= 0:
        return _penalty_t(lang, "permanent")
    if seconds < 60:
        return _penalty_t(lang, "duration_seconds", n=seconds)
    if seconds < 3600:
        return _penalty_t(lang, "duration_minutes", n=seconds // 60)
    if seconds < 86400:
        return _penalty_t(lang, "duration_hours", n=seconds // 3600)
    return _penalty_t(lang, "duration_days", n=seconds // 86400)


async def apply_penalty(bot, chat_id, user_id, penalty_type,
                        duration=0, reason="", *, moderator=None,
                        username="", first_name="", chat_name="",
                        lang="ar", raise_on_outcome=False):
    try:
        if penalty_type not in (
            "ban", "mute", "kick", "restrict", "warn", "unban"):
            message = _penalty_t(
                lang, "unknown_penalty", ptype=penalty_type)
            if raise_on_outcome:
                raise PenaltyRejected(message)
            return False, message
        try:
            moderator_id = moderator or getattr(bot, "id", 0) or 0
            is_dev_target = CONFIG.is_developer(user_id)
            is_self_penalty = (moderator_id == user_id)
            if is_dev_target and not is_self_penalty:
                logger.warning(
                    "👑 رفض معاقبة المطور %s بـ %s (moderator=%s)",
                    user_id, penalty_type, moderator_id)
                message = _penalty_t(lang, "cannot_penalize_dev")
                if raise_on_outcome:
                    raise PenaltyRejected(message)
                return False, message
        except PenaltyRejected:
            raise
        except Exception as _dev_e:
            logger.debug("apply_penalty dev check: %s", _dev_e)
        try:
            bot_id = getattr(bot, "id", None)
            if bot_id is not None and int(user_id) == int(bot_id):
                message = _penalty_t(lang, "cannot_penalize_bot")
                if raise_on_outcome:
                    raise PenaltyRejected(message)
                return False, message
        except PenaltyRejected:
            raise
        except Exception:
            pass
        strategy = PenaltyFactory.get_strategy(penalty_type)
        if strategy is None:
            message = _penalty_t(
                lang, "unknown_penalty", ptype=penalty_type)
            if raise_on_outcome:
                raise PenaltyRejected(message)
            return False, message
        try:
            ok, result_msg = await strategy.apply(
                bot, chat_id, user_id, duration=duration)
        except asyncio.CancelledError:
            raise
        except (PenaltyRejected, PenaltyOutcomeUnknown) as e:
            if raise_on_outcome:
                raise
            logger.warning(
                "apply_penalty strategy | %s chat=%s user=%s: %s",
                penalty_type, chat_id, user_id, e)
            ok = False
            result_msg = str(e)[:100]
        except Exception as e:
            logger.warning(
                "apply_penalty strategy | %s chat=%s user=%s: %s",
                penalty_type, chat_id, user_id, e)
            ok = False
            result_msg = str(e)[:100]
        try:
            if hasattr(DB, "add_admin_log"):
                await DB.add_admin_log(
                    chat_id=chat_id,
                    admin_id=moderator or (getattr(bot, "id", 0) or 0),
                    action=f"penalty_{penalty_type}",
                    target_id=user_id,
                    reason=(reason or "")[:200])
        except TypeError:
            try:
                await DB.add_admin_log(
                    chat_id,
                    moderator or (getattr(bot, "id", 0) or 0),
                    f"penalty_{penalty_type}",
                    user_id)
            except Exception as e2:
                logger.debug("apply_penalty admin_log (legacy): %s", e2)
        except Exception as e:
            logger.debug("apply_penalty admin_log: %s", e)
        name = first_name or username or str(user_id)
        if ok:
            msg = _penalty_t(lang, f"success_{penalty_type}", name=name)
        else:
            msg = _penalty_t(lang, f"fail_{penalty_type}")
            if result_msg:
                msg = f"{msg} — {result_msg[:80]}"
        return ok, msg
    except asyncio.CancelledError:
        raise
    except (PenaltyRejected, PenaltyOutcomeUnknown):
        raise
    except Exception as e:
        logger.error(
            "apply_penalty unexpected | %s chat=%s user=%s: %s",
            penalty_type, chat_id, user_id, e, exc_info=True)
        return False, f"❌ خطأ غير متوقع: {str(e)[:80]}"

# ═══════════════════════════════════════════════════════════════════════════
# 15. الردود التلقائية
# ═══════════════════════════════════════════════════════════════════════════

_usage_updates: Dict[Tuple[int, str], int] = {}
_USAGE_FLUSH_LIMIT = 50
_USAGE_FLUSH_INTERVAL = 60
_USAGE_FAILURE_MAX_RETRIES = 5
_usage_failure_counts: Dict[Tuple[int, str], int] = {}
_usage_lock = asyncio.Lock()
_flush_in_progress = False


async def _increment_usage_async(chat_id: int, keyword: str):
    """v7.10.28 FIX-SLOW-UPDATE-AR: fire-and-forget بدل await."""
    async with _usage_lock:
        key = (chat_id, keyword.lower())
        _usage_updates[key] = _usage_updates.get(key, 0) + 1
        should_flush = len(_usage_updates) >= _USAGE_FLUSH_LIMIT
    if should_flush:
        try:
            _flush_task = asyncio.create_task(_flush_usage_updates())
        except Exception as _fe:
            logger.debug("spawn flush_usage: %s", _fe)
            _flush_task = None
        if _flush_task is not None:
            try:
                _warmup_bg_tasks.add(_flush_task)
            except Exception:
                pass

            def _flush_done_cb(t):
                try:
                    _warmup_bg_tasks.discard(t)
                    if not t.cancelled():
                        exc = t.exception()
                        if exc:
                            logger.debug("flush_usage task: %s", exc)
                except Exception:
                    pass
            try:
                _flush_task.add_done_callback(_flush_done_cb)
            except Exception:
                pass


async def _flush_usage_updates():
    global _flush_in_progress
    async with _usage_lock:
        if _flush_in_progress:
            data = None
            should_retry = True
        elif not _usage_updates:
            return
        else:
            _flush_in_progress = True
            data = list(_usage_updates.items())
            _usage_updates.clear()
            should_retry = False

    if should_retry:
        await asyncio.sleep(0.5)
        async with _usage_lock:
            if _flush_in_progress or not _usage_updates:
                return
            _flush_in_progress = True
            data = list(_usage_updates.items())
            _usage_updates.clear()

    try:
        failed: Dict[Tuple[int, str], int] = {}
        # 🆕 v7.9.19 PERF-BATCH-FLUSH: تحويل N UPDATE متسلسلة إلى
        # executemany واحد (round-trip واحد بدل N). كان الكود القديم
        # ينفّذ UPDATE لكل (chat_id, keyword) على حدة في حلقة، فلو كان
        # هناك 100 عنصر → 100 round-trip × ~60ms = 6s (الاستعلام #5
        # الأبطأ في /slow_queries). executemany يُنفّذها في transaction
        # واحد على اتصال واحد → ~100ms فقط بغض النظر عن العدد.
        # الحفاظ على error handling: لو فشل الـ batch ككل، نرجع للوضع
        # التسلسلي (backward-compat) ثم نُعيد إدراج الفاشلة فقط.
        batch_params = [
            (count, chat_id, keyword)
            for (chat_id, keyword), count in data
        ]
        try:
            await DB.executemany(
                "UPDATE auto_replies SET usage_count = usage_count + ? "
                "WHERE chat_id=? AND keyword=?",
                batch_params,
            )
            # نجح الـ batch كله — أزل كل مفاتيح الفشل السابقة
            for (chat_id, keyword), _count in data:
                _usage_failure_counts.pop((chat_id, keyword), None)
        except Exception as batch_err:
            # الـ batch فشل — ارجع للوضع التسلسلي لمعرفة أي عنصر فشل
            logger.debug(
                "batch flush_usage فشل (%s) — الرجوع للتسلسلي",
                batch_err)
            for (chat_id, keyword), count in data:
                try:
                    await DB.execute(
                        "UPDATE auto_replies SET usage_count = "
                        "usage_count + ? WHERE chat_id=? AND keyword=?",
                        (count, chat_id, keyword))
                    _usage_failure_counts.pop((chat_id, keyword), None)
                except Exception as e:
                    logger.error(
                        "❌ فشل usage_count (%s, %s): %s",
                        chat_id, keyword, e)
                    fk = (chat_id, keyword)
                    fails = _usage_failure_counts.get(fk, 0) + 1
                    _usage_failure_counts[fk] = fails
                    if fails <= _USAGE_FAILURE_MAX_RETRIES:
                        failed[fk] = count
                    else:
                        logger.warning(
                            "⚠️ التخلي عن usage_count (%s, %s) "
                            "بعد %d محاولات", chat_id, keyword, fails)
        if failed:
            async with _usage_lock:
                for key, count in failed.items():
                    _usage_updates[key] = _usage_updates.get(key, 0) + count
    finally:
        async with _usage_lock:
            _flush_in_progress = False


async def export_auto_replies(chat_id: int, file_path: str = None) -> int:
    rows = await DB.fetchall(
        "SELECT keyword, reply FROM auto_replies "
        "WHERE chat_id=? AND is_active=1", (chat_id,))
    if not rows:
        return 0
    data = [dict(row) for row in rows]
    if file_path is None:
        file_path = f"auto_replies_{chat_id}.json"

    def _write():
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    await asyncio.to_thread(_write)
    return len(data)


async def import_auto_replies(chat_id: int,
                              file_path_or_data: Union[str, List[Dict]],
                              overwrite: bool = False) -> int:
    try:
        if isinstance(file_path_or_data, str):
            def _read_sync():
                with open(file_path_or_data, "r", encoding="utf-8") as f:
                    return json.load(f)
            data = await asyncio.to_thread(_read_sync)
        else:
            data = file_path_or_data
        if not isinstance(data, list):
            return 0
        count = 0
        for item in data:
            if not isinstance(item, dict):
                continue
            keyword = item.get('keyword', '').strip().lower()
            reply = item.get('reply', '').strip()
            if not keyword or not reply:
                continue
            if overwrite:
                await DB.execute(
                    "DELETE FROM auto_replies "
                    "WHERE chat_id=? AND keyword=?",
                    (chat_id, keyword))
            reply_type = item.get('reply_type', 'text')
            media_id = item.get('media_file_id')
            buttons = item.get('buttons')
            await DB.add_auto_reply(
                chat_id, keyword, reply, reply_type=reply_type,
                media_id=media_id,
                buttons=json.dumps(buttons, ensure_ascii=False)
                if buttons else None)
            count += 1
        _auto_reply_cache.invalidate()
        return count
    except Exception as e:
        logger.error("❌ Import error: %s", e)
        return 0


async def fetch_json_from_url(url: str) -> Optional[Union[list, dict]]:
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https'):
            logger.warning("⛔ مخطط غير مسموح: %s", parsed.scheme)
            return None
        if parsed.hostname not in _ALLOWED_JSON_HOSTS:
            logger.warning(
                "⛔ URL غير مسموح (SSRF): %s", parsed.hostname)
            return None
    except Exception as e:
        logger.warning("⛔ URL غير صالح: %s", e)
        return None
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, allow_redirects=False) as response:
                if response.status in (301, 302, 303, 307, 308):
                    location = response.headers.get('Location', '?')
                    logger.warning(
                        "⛔ redirect مرفوض من %s → %s",
                        parsed.hostname, location)
                    return None
                response.raise_for_status()
                data = await response.json()
                if isinstance(data, (list, dict)):
                    return data
        return None
    except Exception as e:
        logger.error("❌ Fetch JSON error: %s", e)
        return None

# ═══════════════════════════════════════════════════════════════════════════
# 16. الردود من ملف
# ═══════════════════════════════════════════════════════════════════════════

def load_replies_from_file() -> dict:
    try:
        import replies
        importlib.reload(replies)
        replies_data = replies.REPLIES
        if replies_data:
            logger.info(
                "✅ تم تحميل ملف الردود: %d رد تلقائي",
                len(replies_data))
        else:
            logger.warning("⚠️ ملف replies.py موجود لكنه فارغ")
        return replies_data
    except ImportError:
        logger.info("ℹ️ لا يوجد replies.py")
        return {}
    except Exception as e:
        logger.error("❌ خطأ في تحميل replies.py: %s", e)
        return {}


_REPLIES_FROM_FILE = load_replies_from_file()

if _REPLIES_FROM_FILE:
    logger.info(
        "✅ تم تحميل ملف الردود بنجاح: %d رد متاح",
        len(_REPLIES_FROM_FILE))
else:
    logger.info("ℹ️ لا توجد ردود محملة من ملف replies.py")

_COMPILED_REPLIES_LIST: List[Tuple[str, re.Pattern]] = []


def _build_compiled_replies_pattern() -> None:
    global _COMPILED_REPLIES_LIST
    if not _REPLIES_FROM_FILE:
        _COMPILED_REPLIES_LIST = []
        return
    result: List[Tuple[str, re.Pattern]] = []
    for k, v in _REPLIES_FROM_FILE.items():
        if not (isinstance(k, str) and k and isinstance(v, list) and v):
            continue
        try:
            compiled = re.compile(rf'\b{re.escape(k)}\b')
        except re.error as e:
            logger.warning("⚠️ فشل تصريف النمط للمفتاح '%s': %s", k, e)
            continue
        result.append((k, compiled))
    _COMPILED_REPLIES_LIST = result


_build_compiled_replies_pattern()


def get_reply_from_file(keyword: str) -> Optional[str]:
    if not _REPLIES_FROM_FILE or not keyword:
        return None
    keyword = keyword.lower().strip()
    lines = keyword.split('\n')
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if line in _REPLIES_FROM_FILE:
            replies = _REPLIES_FROM_FILE[line]
            return random.choice(replies) if replies else None
        words = line.split()
        for word in words:
            if word in _REPLIES_FROM_FILE:
                replies = _REPLIES_FROM_FILE[word]
                return random.choice(replies) if replies else None
    for key, pattern in _COMPILED_REPLIES_LIST:
        if pattern.search(keyword):
            replies = _REPLIES_FROM_FILE.get(key)
            if isinstance(replies, list) and replies:
                return random.choice(replies)
    return None


def reload_replies_from_file() -> dict:
    global _REPLIES_FROM_FILE
    _REPLIES_FROM_FILE = load_replies_from_file()
    _build_compiled_replies_pattern()
    if _REPLIES_FROM_FILE:
        logger.info(
            "✅ تم إعادة تحميل ملف الردود: %d رد",
            len(_REPLIES_FROM_FILE))
    return _REPLIES_FROM_FILE

# ═══════════════════════════════════════════════════════════════════════════
# 17. المهام الخلفية
# ═══════════════════════════════════════════════════════════════════════════

_channels_publish_cache: Dict[str, Any] = {}

class BackgroundTasks:
    _group_admins_cache: Dict[int, Tuple[float, List[int]]] = {}
    _group_admins_access_count: Dict[int, int] = {}
    _BASE_TTL = 600
    _GROUP_ADMINS_CACHE_MAX_SIZE = 5000

    POOL_MONITOR_INTERVAL = 300
    POOL_ALERT_THRESHOLD = 85.0
    POOL_ALERT_COOLDOWN = 600
    POOL_IDLE_TX_ALERT = 3
    POOL_LOCK_WAITS_ALERT = 5
    _pool_last_logged_bucket: Optional[str] = None
    _auto_publish_tasks: Dict[int, asyncio.Task] = {}

    @staticmethod
    def _adaptive_ttl(chat_id: int) -> int:
        access = BackgroundTasks._group_admins_access_count.get(chat_id, 0)
        if access >= 20:
            return BackgroundTasks._BASE_TTL * 2
        if access >= 10:
            return int(BackgroundTasks._BASE_TTL * 1.5)
        if access >= 5:
            return BackgroundTasks._BASE_TTL
        if access >= 1:
            return int(BackgroundTasks._BASE_TTL * 0.5)
        return 60

    @staticmethod
    def _read_pool_stats() -> Optional[Dict[str, Any]]:
        try:
            if not (getattr(DB, 'USE_POSTGRES', False)
                    or getattr(DB, 'USE_MYSQL', False)):
                return None
            pool = getattr(DB, '_pool', None)
            if pool is None:
                return None
            max_size = pool.get_max_size() if hasattr(
                pool, 'get_max_size') else None
            current_size = pool.get_size() if hasattr(
                pool, 'get_size') else None
            idle_size = pool.get_idle_size() if hasattr(
                pool, 'get_idle_size') else None
            if max_size is None:
                max_size = getattr(pool, 'maxsize', None)
            if current_size is None:
                current_size = getattr(pool, 'size', None)
            if idle_size is None:
                idle_size = getattr(pool, 'freesize', None)
            if max_size is None or current_size is None:
                logger.debug(
                    "_read_pool_stats: سمات pool غير متوقعة")
                return None
            if idle_size is None:
                idle_size = 0
            in_use = max(0, current_size - idle_size)
            util = round((in_use / max_size) * 100, 1) if max_size > 0 else 0.0
            return {
                "max_size": max_size, "current_size": current_size,
                "idle_size": idle_size, "in_use": in_use,
                "utilization_pct": util,
            }
        except Exception as e:
            logger.debug("_read_pool_stats: %s", e)
            return None

    @staticmethod
    async def _read_pg_activity() -> Optional[Dict[str, int]]:
        """🔴 FIX-SLOWQ-3: GROUP BY + cache (120s) + timeout (5s)."""
        global _pg_activity_cache
        now = time.monotonic()
        cached_data, cached_at = _pg_activity_cache
        if cached_data is not None and now - cached_at < _PG_ACTIVITY_TTL:
            return cached_data

        try:
            if not getattr(DB, 'USE_POSTGRES', False):
                return None

            rows = await asyncio.wait_for(
                DB.fetchall(
                    """
                    SELECT state, wait_event_type, count(*) AS n
                    FROM pg_stat_activity
                    WHERE datname = current_database()
                      AND usename = current_user
                    GROUP BY state, wait_event_type
                    """
                ),
                timeout=_PG_ACTIVITY_QUERY_TIMEOUT,
            )

            if rows is None:
                _pg_activity_cache = (None, now)
                return None

            total = 0
            active = 0
            idle = 0
            idle_tx = 0
            lock_waits = 0
            waiting = 0
            for r in rows:
                rd = _row_to_dict(r) or {}
                state = rd.get('state') or ''
                wait_ev = rd.get('wait_event_type') or ''
                try:
                    n = int(rd.get('n') or 0)
                except (TypeError, ValueError):
                    n = 0
                total += n
                if state == 'active':
                    active += n
                elif state == 'idle':
                    idle += n
                elif state == 'idle in transaction':
                    idle_tx += n
                if wait_ev == 'Lock':
                    lock_waits += n
                if wait_ev in ('Lock', 'LWLock', 'BufferPin'):
                    waiting += n

            result = {
                'total': total,
                'active': active,
                'idle': idle,
                'idle_tx': idle_tx,
                'lock_waits': lock_waits,
                'waiting': waiting,
            }
            _pg_activity_cache = (result, now)
            return result
        except asyncio.TimeoutError:
            logger.warning(
                "🐌 _read_pg_activity: timeout %.1fs",
                _PG_ACTIVITY_QUERY_TIMEOUT)
            return None
        except Exception as e:
            logger.debug("_read_pg_activity: %s", e)
            return None

    @staticmethod
    def _format_pool_line(stats: Dict[str, Any]) -> str:
        util = stats["utilization_pct"]
        if util < 50:
            emoji = "🟢"
        elif util < 80:
            emoji = "🟡"
        else:
            emoji = "🔴"
        return (
            f"{emoji} Pool: {stats['in_use']}/{stats['max_size']} "
            f"({util}%) — idle={stats['idle_size']} "
            f"| current={stats['current_size']}")

    @staticmethod
    def _pool_util_bucket(util: float) -> str:
        if util < 50:
            return "low"
        if util < 80:
            return "medium"
        if util < 85:
            return "high"
        return "critical"

    @staticmethod
    async def _send_pool_alert(bot, stats, pg_activity, alert_type):
        try:
            lines: List[str] = []
            if alert_type == "util" and stats is not None:
                lines.append("🚨 <b>تنبيه Pool</b>\n")
                lines.append(
                    f"📊 الاستخدام: {stats['in_use']}/{stats['max_size']} "
                    f"({stats['utilization_pct']}%)")
                lines.append(f"🆓 فاضي: {stats['idle_size']}")
                lines.append(f"🔗 مفتوح: {stats['current_size']}")
                lines.append("\n⚠️ راجع الاستعلامات البطيئة!")
            elif alert_type == "idle_tx" and pg_activity is not None:
                lines.append("🔴 <b>تنبيه: idle-in-transaction</b>\n")
                lines.append(f"⏸️ اتصالات عالقة: {pg_activity.get('idle_tx')}")
                lines.append(f"📊 إجمالي: {pg_activity.get('total')}")
                lines.append(f"✅ نشطة: {pg_activity.get('active')}")
                lines.append(f"💤 idle: {pg_activity.get('idle')}")
                lines.append("")
                lines.append("⚠️ اتصال بدأ معاملة ولم يُكملها —")
                lines.append("قد يمنع VACUUM من تنظيف الصفوف القديمة.")
            elif alert_type == "lock_waits" and pg_activity is not None:
                lines.append("🔒 <b>تنبيه: قفل في الانتظار</b>\n")
                lines.append(f"⏳ منتظرون: {pg_activity.get('lock_waits')}")
                lines.append(f"🔗 waiting: {pg_activity.get('waiting')}")
                lines.append(f"📊 إجمالي: {pg_activity.get('total')}")
                lines.append("\n⚠️ احتمال deadlock أو استعلام طويل.")
            else:
                return
            lines.append(f"\n🕐 {TimeUtils.mecca_iso()}")
            if bot is None:
                return
            await bot.send_message(
                CONFIG.PRIMARY_OWNER_ID, "\n".join(lines),
                parse_mode='HTML', disable_web_page_preview=True)
        except Exception as alert_err:
            logger.debug("_send_pool_alert: %s", alert_err)

    @staticmethod
    async def monitor_pool(bot=None) -> None:
        last_util_alert = 0.0
        last_idle_tx_alert = 0.0
        last_lock_alert = 0.0
        await asyncio.sleep(30)
        while True:
            try:
                stats = BackgroundTasks._read_pool_stats()
                pg_activity = await BackgroundTasks._read_pg_activity()
                now = time.time()
                if stats is not None:
                    bucket = BackgroundTasks._pool_util_bucket(
                        stats["utilization_pct"])
                    if bucket != BackgroundTasks._pool_last_logged_bucket:
                        BackgroundTasks._pool_last_logged_bucket = bucket
                        line = BackgroundTasks._format_pool_line(stats)
                        if bucket == "critical":
                            logger.warning(line)
                        else:
                            logger.info(line)
                if bot is not None:
                    if stats is not None:
                        util = stats["utilization_pct"]
                        if (util >= BackgroundTasks.POOL_ALERT_THRESHOLD
                                and now - last_util_alert > BackgroundTasks.POOL_ALERT_COOLDOWN):
                            last_util_alert = now
                            await BackgroundTasks._send_pool_alert(
                                bot, stats, pg_activity, "util")
                    if pg_activity is not None:
                        idle_tx = pg_activity.get('idle_tx', 0)
                        if (idle_tx >= BackgroundTasks.POOL_IDLE_TX_ALERT
                                and now - last_idle_tx_alert > BackgroundTasks.POOL_ALERT_COOLDOWN):
                            last_idle_tx_alert = now
                            await BackgroundTasks._send_pool_alert(
                                bot, stats, pg_activity, "idle_tx")
                        lock_waits = pg_activity.get('lock_waits', 0)
                        if (lock_waits >= BackgroundTasks.POOL_LOCK_WAITS_ALERT
                                and now - last_lock_alert > BackgroundTasks.POOL_ALERT_COOLDOWN):
                            last_lock_alert = now
                            await BackgroundTasks._send_pool_alert(
                                bot, stats, pg_activity, "lock_waits")
            except Exception as e:
                logger.debug("monitor_pool: %s", e)
            await asyncio.sleep(BackgroundTasks.POOL_MONITOR_INTERVAL)

    @staticmethod
    async def monitor_pool_alert(bot) -> None:
        await BackgroundTasks.monitor_pool(bot)

    @staticmethod
    async def _get_admin_ids_cached(bot, chat_id: int,
                                     force_refresh: bool = False) -> List[int]:
        now = time.time()
        if not force_refresh and chat_id in BackgroundTasks._group_admins_cache:
            cached_time, cached_ids = BackgroundTasks._group_admins_cache[chat_id]
            ttl = BackgroundTasks._adaptive_ttl(chat_id)
            if now - cached_time < ttl:
                BackgroundTasks._group_admins_access_count[chat_id] = \
                    BackgroundTasks._group_admins_access_count.get(chat_id, 0) + 1
                return cached_ids
        try:
            admins = await bot.get_chat_administrators(chat_id)
            admin_ids = [a.user.id for a in admins
                         if a.user and not a.user.is_bot]
            if not admin_ids:
                logger.warning(
                    "⚠️ get_chat_administrators(%s) رجعت فارغة — "
                    "تخطي التخزين", chat_id)
                if chat_id in BackgroundTasks._group_admins_cache:
                    return BackgroundTasks._group_admins_cache[chat_id][1]
                return []
            if len(BackgroundTasks._group_admins_cache) > BackgroundTasks._GROUP_ADMINS_CACHE_MAX_SIZE:
                target_size = int(
                    BackgroundTasks._GROUP_ADMINS_CACHE_MAX_SIZE * 0.8)
                evict_count = max(1, len(BackgroundTasks._group_admins_cache) - target_size)
                candidates = [
                    k for k in BackgroundTasks._group_admins_cache.keys()
                    if k != chat_id
                ]
                if candidates:
                    candidates.sort(key=lambda k: BackgroundTasks.
                                     _group_admins_access_count.get(k, 0))
                    for k in candidates[:evict_count]:
                        BackgroundTasks._group_admins_cache.pop(k, None)
                        BackgroundTasks._group_admins_access_count.pop(k, None)
            BackgroundTasks._group_admins_cache[chat_id] = (now, admin_ids)
            BackgroundTasks._group_admins_access_count[chat_id] = 1
            return admin_ids
        except Exception as e:
            logger.debug("⚠️ فشل جلب مشرفي %s: %s", chat_id, e)
            if chat_id in BackgroundTasks._group_admins_cache:
                return BackgroundTasks._group_admins_cache[chat_id][1]
            return []

    @staticmethod
    async def _publish_post(bot, channel_id: int, post: dict, *, before_send=None, after_send=None) -> bool | str:
        """Send once. Any transport/follow-up error is ambiguous, never retried."""
        _SEND_KWARGS = {
            "read_timeout": 60.0, "write_timeout": 60.0,
            "connect_timeout": 30.0, "pool_timeout": 15.0,
        }
        text = post.get('text', '') or ''
        media_type = post.get('media_type')
        media_file_id = post.get('media_file_id')
        supported_media_types = _CAPTION_MEDIA_TYPES | {
            "voice", "sticker", "video_note",
        }
        if (
            bool(media_type) != bool(media_file_id)
            or (media_type and media_type not in supported_media_types)
        ):
            logger.error(
                "PUBLISH-INVALID-MEDIA post=%s type=%s has_file_id=%s; "
                "refusing to mark as published",
                post.get("id"), media_type, bool(media_file_id),
            )
            return False
        if not text and not media_type and not media_file_id:
            return False
        caption = text[:1024] if text else None
        delivery_confirmed = False

        class _PublishClaimNotOwned(Exception):
            pass

        async def _notify_sent(sent):
            if after_send is not None:
                await after_send(sent)

        async def _send_followup_text():
            nonlocal delivery_confirmed
            if not text:
                return
            remaining = (
                text[1024:] if media_type in _CAPTION_MEDIA_TYPES else text
            )
            if not remaining:
                return
            for i in range(0, len(remaining), 4096):
                chunk = remaining[i:i + 4096]
                sent = await bot.send_message(
                    channel_id, chunk, **_SEND_KWARGS)
                delivery_confirmed = True
                await _notify_sent(sent)
                if i + 4096 < len(remaining):
                    await asyncio.sleep(0.3)

        async def _send():
            nonlocal delivery_confirmed
            if before_send is not None and not await before_send():
                raise _PublishClaimNotOwned()
            if media_type == 'photo' and media_file_id:
                sent = await bot.send_photo(
                    channel_id, media_file_id, caption=caption,
                    **_SEND_KWARGS)
                delivery_confirmed = True
                await _notify_sent(sent)
                await _send_followup_text()
                return sent
            elif media_type == 'video' and media_file_id:
                sent = await bot.send_video(
                    channel_id, media_file_id, caption=caption,
                    **_SEND_KWARGS)
                delivery_confirmed = True
                await _notify_sent(sent)
                await _send_followup_text()
                return sent
            elif media_type == 'document' and media_file_id:
                sent = await bot.send_document(
                    channel_id, media_file_id, caption=caption,
                    **_SEND_KWARGS)
                delivery_confirmed = True
                await _notify_sent(sent)
                await _send_followup_text()
                return sent
            elif media_type == 'audio' and media_file_id:
                sent = await bot.send_audio(
                    channel_id, media_file_id, caption=caption,
                    **_SEND_KWARGS)
                delivery_confirmed = True
                await _notify_sent(sent)
                await _send_followup_text()
                return sent
            elif media_type == 'voice' and media_file_id:
                sent = await bot.send_voice(
                    channel_id, media_file_id, **_SEND_KWARGS)
                delivery_confirmed = True
                await _notify_sent(sent)
                await _send_followup_text()
                return sent
            elif media_type == 'animation' and media_file_id:
                sent = await bot.send_animation(
                    channel_id, media_file_id, caption=caption,
                    **_SEND_KWARGS)
                delivery_confirmed = True
                await _notify_sent(sent)
                await _send_followup_text()
                return sent
            elif media_type == 'sticker' and media_file_id:
                sent = await bot.send_sticker(
                    channel_id, media_file_id, **_SEND_KWARGS)
                delivery_confirmed = True
                await _notify_sent(sent)
                await _send_followup_text()
                return sent
            elif media_type == 'video_note' and media_file_id:
                sent = await bot.send_video_note(
                    channel_id, media_file_id, **_SEND_KWARGS)
                delivery_confirmed = True
                await _notify_sent(sent)
                await _send_followup_text()
                return sent
            if len(text) > 4096:
                sent = None
                for i in range(0, len(text), 4096):
                    sent = await bot.send_message(
                        channel_id, text[i:i + 4096], **_SEND_KWARGS)
                    delivery_confirmed = True
                    await _notify_sent(sent)
                    if i + 4096 < len(text):
                        await asyncio.sleep(0.3)
                return sent
            sent = await bot.send_message(
                channel_id, text if text else ".", **_SEND_KWARGS)
            delivery_confirmed = True
            await _notify_sent(sent)
            return sent

        try:
            await _send()
            return True
        except _PublishClaimNotOwned:
            logger.error(
                "PUBLISH-DELIVERY-BLOCKED post=%s channel=%s; "
                "claim ownership lost before Telegram call",
                post.get("id"), channel_id,
            )
            return False
        except Forbidden as e:
            if delivery_confirmed:
                logger.critical(
                    "PUBLISH-PARTIAL-DELIVERY-FORBIDDEN post=%s channel=%s "
                    "error=%s; claim retained",
                    post.get("id"), channel_id, e, exc_info=True,
                )
                return "forbidden_partial"
            logger.warning(
                "PUBLISH-FORBIDDEN post=%s channel=%s error=%s; "
                "Telegram rejected before delivery",
                post.get("id"), channel_id, e,
            )
            return "forbidden"
        except RetryAfter as e:
            if not delivery_confirmed:
                logger.warning(
                    "PUBLISH-RATE-LIMIT-REJECTED post=%s channel=%s "
                    "retry_after=%s; Telegram rejected before delivery",
                    post.get("id"), channel_id, e.retry_after,
                )
                return "rate_limited"
            logger.critical(
                "PUBLISH-PARTIAL-DELIVERY post=%s channel=%s "
                "RetryAfter=%s after prior chunk; claim retained",
                post.get("id"), channel_id, e.retry_after,
                exc_info=True,
            )
            return "ambiguous"
        except Exception as e:
            # Telegram may have accepted the request before the response was
            # lost. Keep published=2 and never issue a fallback/retry.
            logger.critical(
                "PUBLISH-DELIVERY-AMBIGUOUS post=%s channel=%s "
                "error=%s: %s; claim retained, automatic retry blocked",
                post.get("id"), channel_id, type(e).__name__, e,
                exc_info=True,
            )
            return "ambiguous"

    @staticmethod
    def _unwrap_get_next_post(result) -> Tuple[Optional[Dict], bool]:
        if result is None:
            return None, False
        if isinstance(result, tuple) and len(result) == 2:
            post_dict, was_recycled = result
            if post_dict is None or isinstance(post_dict, dict):
                return post_dict, bool(was_recycled)
            return None, False
        if isinstance(result, dict):
            return result, False
        return None, False

    @staticmethod
    async def _publish_single_channel(bot, ch, published_count,
                                       has_sub: bool = None) -> bool | str:
        claim_attempted = False
        claim_version = None
        try:
            # Reconcile already-delivered posts before subscription gating.
            # Delivery happened in Telegram even if the subscription expired
            # while DB confirmation was unavailable; finish that state safely.
            reconcile_claims = getattr(
                DB, "reconcile_delivered_publish_claims", None
            )
            if reconcile_claims is not None:
                reconciled = await reconcile_claims(ch['id'])
                if reconciled:
                    logger.warning(
                        "PUBLISH-CLAIM-RECOVERY channel=%s reconciled=%s",
                        ch['id'], reconciled,
                    )
            user_id = ch.get('user_id') if isinstance(ch, dict) else None
            if has_sub is None:
                try:
                    has_sub = (await DB.has_active_subscription(user_id)
                               if user_id else False)
                except asyncio.CancelledError:
                    raise
                except Exception as subscription_error:
                    logger.warning(
                        "AUTO-PUBLISH-SUBSCRIPTION-DB-RETRY channel=%s "
                        "user=%s error=%s: %s",
                        ch.get("id"), user_id,
                        type(subscription_error).__name__, subscription_error,
                        exc_info=True,
                    )
                    return "db_retry"
            if not has_sub:
                logger.info(
                    "⏭️ تخطي القناة %s لانتهاء الاشتراك", ch.get('id'))
                return False
            # Release only expired claims proven not to have reached Telegram.
            # Legacy and ambiguous claims without a receipt remain protected.
            await DB.release_expired_pre_delivery_claims(ch['id'])
            raw_result = await DB.get_next_post(
                ch['id'], require_due_schedule=True)
            post, recycled = BackgroundTasks._unwrap_get_next_post(raw_result)
            if not post:
                # The channel list may still contain a channel whose schedule
                # advanced after the list was cached. Force the next cycle to
                # rebuild eligibility from the database instead of retrying a
                # stale due-channel entry for the full cache TTL.
                if _channels_publish_cache:
                    _channels_publish_cache.clear()
                    logger.info(
                        "AUTO-PUBLISH-CHANNEL-CACHE-INVALIDATED "
                        "channel=%s reason=no_eligible_post", ch['id'],
                    )
                return False

            claim_attempted = True
            claim_kwargs = {"require_due_schedule": True}
            if "publish_schedule_marker" in post:
                claim_kwargs.update(
                    expected_schedule_marker=post.get("publish_schedule_marker"),
                    validate_schedule_marker=True,
                )
            claim_kwargs["return_claim_version"] = True
            claimed = await DB.claim_post_for_publish(
                post['id'], ch['id'], **claim_kwargs)
            if not claimed:
                return False
            if type(claimed) is not int or claimed < 0:
                logger.critical(
                    "PUBLISH-CLAIM-VERSION-INVALID post=%s channel=%s; "
                    "claim retained and delivery blocked",
                    post["id"], ch["id"],
                )
                return "db_pending"
            claim_version = claimed
            claim_version_kwargs = {"claim_version": claim_version}

            async def _persist_publish_receipt(sent):
                message_id = getattr(sent, "message_id", None)
                sent_chat = getattr(getattr(sent, "chat", None), "id", None)
                if message_id is None or sent_chat is None:
                    raise RuntimeError(
                        "Telegram send succeeded without a verifiable message receipt"
                    )
                attempt = 0
                while True:
                    try:
                        saved = await DB.record_publish_telegram_receipt(
                            post['id'], ch['id'], sent_chat, message_id,
                            claim_version=claim_version,
                        )
                        if saved:
                            return
                        raise _PublishReceiptClaimRejected(
                            "claim changed before receipt persistence"
                        )
                    except asyncio.CancelledError:
                        raise
                    except _PublishReceiptClaimRejected:
                        raise
                    except Exception as receipt_error:
                        attempt += 1
                        delay = min(60.0, float(2 ** min(attempt - 1, 6)))
                        logger.error(
                            "PUBLISH-RECEIPT-DB-RETRY post=%s channel=%s "
                            "message_id=%s attempt=%s retry_in=%.1fs error=%s",
                            post['id'], ch['id'], message_id,
                            attempt, delay, receipt_error, exc_info=True,
                        )
                        await asyncio.sleep(delay)

            class _PublishReceiptClaimRejected(Exception):
                pass

            delivery = await BackgroundTasks._publish_post(
                bot, ch['channel_id'], post,
                before_send=lambda: DB.mark_publish_delivery_started(
                    post['id'], ch['id'], claim_version=claim_version,
                ),
                after_send=_persist_publish_receipt,
            )
            if delivery in ("forbidden", "forbidden_partial"):
                ban_confirmed = False
                try:
                    ban_confirmed = await DB.ban_channel_after_publish_forbidden(
                        ch["id"], post["id"],
                        release_claim=(delivery == "forbidden"),
                        **claim_version_kwargs,
                    )
                except Exception as ban_error:
                    logger.critical(
                        "PUBLISH-FORBIDDEN-ATOMIC-STOP-FAILED "
                        "channel=%s post=%s error=%s; claim retained",
                        ch["id"], post["id"], ban_error, exc_info=True,
                    )
                deleted = 0
                if ban_confirmed:
                    try:
                        deleted = await DB.execute(
                            "DELETE FROM posts WHERE channel_db_id = ? "
                            "AND published = 0",
                            (ch["id"],),
                        )
                    except Exception as cleanup_error:
                        logger.warning(
                            "PUBLISH-FORBIDDEN-CLEANUP-FAILED channel=%s error=%s",
                            ch["id"], cleanup_error, exc_info=True,
                        )
                else:
                    logger.critical(
                        "PUBLISH-FORBIDDEN-CLAIM-HELD channel=%s post=%s; "
                        "channel ban was not confirmed",
                        ch["id"], post["id"],
                    )
                logger.warning(
                    "PUBLISH-FORBIDDEN channel=%s post=%s partial=%s "
                    "pending_deleted=%s",
                    ch["id"], post["id"],
                    delivery == "forbidden_partial", deleted,
                )
                if user_id:
                    with suppress(Exception):
                        await safe_send(
                            bot, user_id,
                            "⚠️ تعذّر النشر لأن البوت لم يعد يملك صلاحية "
                            "النشر في القناة. تم إيقاف النشر لهذه القناة.")
                try:
                    from handlers.handlers_callback import _metrics_inc
                    _metrics_inc('publishes_forbidden')
                    _metrics_inc('publishes_failed')
                except Exception:
                    pass
                return (
                    "db_pending"
                    if delivery == "forbidden_partial" or not ban_confirmed
                    else False
                )

            if delivery == "rate_limited":
                released = await DB.release_post_publish_claim(
                    post['id'], ch['id'], **claim_version_kwargs)
                if not released:
                    logger.critical(
                        "PUBLISH-RATE-LIMIT-CLAIM-RELEASE-UNCONFIRMED "
                        "post=%s channel=%s; claim remains held",
                        post['id'], ch['id'],
                    )
                    return "db_pending"
                logger.info(
                    "PUBLISH-RATE-LIMIT-RETRYABLE post=%s channel=%s; "
                    "claim released without incrementing post fail_count",
                    post['id'], ch['id'],
                )
                try:
                    from handlers.handlers_callback import _metrics_inc
                    _metrics_inc('publishes_rate_limited')
                except Exception:
                    pass
                return False

            if delivery == "ambiguous":
                logger.critical(
                    "PUBLISH-CLAIM-HELD post=%s channel=%s; "
                    "manual reconciliation required",
                    post['id'], ch['id'],
                )
                return "db_pending"

            if delivery is True:
                complete_delivery = getattr(
                    DB, "mark_publish_telegram_delivery_complete", None
                )
                if complete_delivery is not None:
                    complete_attempt = 0
                    while True:
                        try:
                            complete_ok = await complete_delivery(
                                post['id'], ch['id'], ch['channel_id'],
                                claim_version=claim_version,
                            )
                            if complete_ok:
                                break
                            logger.critical(
                                "PUBLISH-DELIVERY-COMPLETE-UNCONFIRMED "
                                "post=%s channel=%s; claim retained",
                                post['id'], ch['id'],
                            )
                            return "db_pending"
                        except asyncio.CancelledError:
                            raise
                        except Exception as complete_error:
                            complete_attempt += 1
                            complete_delay = min(
                                60.0, float(2 ** min(complete_attempt - 1, 6)))
                            logger.error(
                                "PUBLISH-DELIVERY-COMPLETE-RETRY "
                                "post=%s channel=%s attempt=%s retry_in=%.1fs "
                                "error=%s",
                                post['id'], ch['id'], complete_attempt,
                                complete_delay, complete_error, exc_info=True,
                            )
                            await asyncio.sleep(complete_delay)
                mark_ok = False
                last_err = None
                confirm_attempt = 0
                while True:
                    try:
                        mark_ok = await DB.mark_published_and_advance(
                            ch['id'], post['id'],
                            raise_on_error=True,
                            **claim_version_kwargs) is True
                        if mark_ok:
                            break
                        last_err = RuntimeError(
                            "mark_published_and_advance returned False")
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception as _e:
                        # Telegram has already acknowledged this send. Retry
                        # only the database completion; never call Telegram
                        # again for this claim. The DB method is idempotent
                        # for the case where COMMIT succeeded but its reply
                        # was lost.
                        last_err = _e
                        confirm_attempt += 1
                        retry_delay = min(
                            60.0, float(2 ** min(confirm_attempt - 1, 6)))
                        logger.error(
                            "PUBLISH-DB-CONFIRM-RETRY post=%s channel=%s "
                            "attempt=%s next_retry_in=%.1fs error=%s",
                            post['id'], ch['id'], confirm_attempt,
                            retry_delay, _e, exc_info=True,
                        )
                        await asyncio.sleep(retry_delay)
                if not mark_ok:
                    logger.critical(
                        "🚨 Telegram accepted publish for %s, but database "
                        "completion was not confirmed for post=%s: %s. "
                        "Claim remains held; no automatic resend.",
                        ch['channel_id'], post['id'], last_err)
                    return "db_pending"
                if published_count == 0 or recycled:
                    if user_id:
                        with suppress(Exception):
                            await safe_send(
                                bot, user_id, "✅ تم نشر منشور في قناتك")
                try:
                    from bot import record_bot_metric
                    record_bot_metric("posts_success")
                except ImportError as _ie:
                    logger.warning(
                        "⚠️ record_bot_metric غير متاح — metrics ستكون 0 | err=%s",
                        _ie)
                except Exception as _me:
                    logger.warning(
                        "⚠️ record_bot_metric فشل | err=%s: %s",
                        type(_me).__name__, _me)
                try:
                    from handlers_callback import _metrics_inc
                    _metrics_inc('publishes_success')
                except Exception as _me:
                    logger.debug("_metrics_inc success: %s", _me)
                return True

            # False is reserved for a pre-send validation failure. Release
            # first; increment_post_fail itself refuses claimed rows.
            released = await DB.release_post_publish_claim(
                post['id'], ch['id'], **claim_version_kwargs)
            if released:
                await DB.increment_post_fail(post['id'])
            try:
                from bot import record_bot_metric
                record_bot_metric("posts_failed")
            except Exception as _me:
                logger.warning("⚠️ posts_failed metric: %s", _me)
            try:
                from handlers_callback import _metrics_inc
                _metrics_inc('publishes_failed')
            except Exception as _me:
                logger.debug("_metrics_inc failed: %s", _me)
            return False
        except Exception as e:
            logger.error(
                "❌ خطأ في قناة %s: %s",
                ch.get('id', 'غير معروفة'), e, exc_info=True)
            if claim_attempted:
                logger.critical(
                    "PUBLISH-CLAIM-HELD channel=%s post=%s; "
                    "claim outcome uncertain, refusing automatic retry",
                    ch.get('id'), (post or {}).get('id') if 'post' in locals() else None,
                )
                return "db_pending"
            return False

    @staticmethod
    async def auto_publish(bot) -> None:
        """
        ناشر تلقائي — v7.10.23 FIX-PD-1.
        يستخدم event-triggered wait (15s timeout) بدل sleep(60).
        """
        await asyncio.sleep(10)
        max_channels = getattr(CONFIG, 'MAX_CHANNELS_PER_CYCLE', 20)

        def _get_semaphore_size(n: int) -> int:
            # v7.10.28 FIX-SLOW-POOL-STORM: دائماً 3 — pool safety أولاً
            _ = n
            return 3

        BackgroundTasks._auto_publish_tasks = {}
        try:
            while True:
                try:
                    channels = None
                    _cpc = _channels_publish_cache.get("result")
                    if _cpc and (time.monotonic() - _cpc[1]) < 60.0:
                        channels = _cpc[0]
                    if not channels:
                        channels = await asyncio.wait_for(
                            DB.get_channels_to_publish(max_channels), timeout=10)
                        _channels_publish_cache["result"] = (channels, time.monotonic())
                    if not channels:
                        try:
                            await asyncio.wait_for(
                                _get_publish_trigger().wait(),
                                timeout=_PUBLISH_SIGNAL_TIMEOUT_SECONDS,
                            )
                            _get_publish_trigger().clear()
                            logger.debug(
                                "⚡ auto_publish: signal (no channels) — "
                                "wake-up immediately")
                        except asyncio.TimeoutError:
                            pass
                        continue

                    sem_size = _get_semaphore_size(len(channels))
                    semaphore = asyncio.Semaphore(sem_size)
                    active = BackgroundTasks._auto_publish_tasks
                    for ch in channels:
                        channel_id = ch['id']
                        if (channel_id in active
                                and not active[channel_id].done()):
                            continue
                        published_count = ch.get('published_count', 0)
                        # Resolve subscription inside the channel task so
                        # transient DB errors cannot masquerade as expired plans.
                        has_sub = None

                        async def run_publish(ch=ch, bot=bot,
                                              published_count=published_count,
                                              semaphore=semaphore,
                                              has_sub=has_sub):
                            try:
                                async with semaphore:
                                    success = await BackgroundTasks._publish_single_channel(
                                        bot, ch, published_count,
                                        has_sub=has_sub)
                                if success is True:
                                    logger.info(
                                        "✅ قناة %s نشرت وتم تأكيد حفظها؛ "
                                        "موعد النشر التالي تحكمه الجدولة المحفوظة.",
                                        ch['id'])
                                    invalidate_publish_channels_cache(
                                        "publish_completed")
                                elif success == "db_pending":
                                    logger.critical(
                                        "⚠️ Telegram publish for channel %s "
                                        "was accepted but DB confirmation is "
                                        "pending; claim retained and no resend.",
                                        ch['id'])
                                    await asyncio.sleep(
                                        _PUBLISH_AMBIGUOUS_RECHECK_SECONDS)
                                elif success == "db_retry":
                                    logger.warning(
                                        "AUTO-PUBLISH-CHANNEL-RETRY channel=%s "
                                        "reason=subscription_database_error "
                                        "retry_in=15s",
                                        ch["id"],
                                    )
                                    # Drop the 60s due-channel cache before the
                                    # retry cooldown, so the next cycle re-reads DB.
                                    invalidate_publish_channels_cache(
                                        "subscription_database_retry"
                                    )
                                    await asyncio.sleep(15)
                                    # Wake the outer loop after the cooldown; the earlier
                                    # invalidation signal may already have been consumed.
                                    trigger_auto_publish()
                                    logger.info(
                                        "AUTO-PUBLISH-CHANNEL-RETRY-WAKE channel=%s",
                                        ch["id"],
                                    )
                            except asyncio.CancelledError:
                                logger.debug(
                                    "⏹️ auto_publish task ch=%s cancelled",
                                    ch['id'])
                                raise

                        task = asyncio.create_task(run_publish())
                        active[channel_id] = task
                        await asyncio.sleep(0.3)
                    for cid in list(active.keys()):
                        if active[cid].done():
                            with suppress(Exception):
                                active[cid].result()
                            del active[cid]

                    try:
                        await asyncio.wait_for(
                            _get_publish_trigger().wait(),
                            timeout=_PUBLISH_SIGNAL_TIMEOUT_SECONDS,
                        )
                        _get_publish_trigger().clear()
                        logger.debug(
                            "⚡ auto_publish: signal after cycle — "
                            "wake-up immediately")
                    except asyncio.TimeoutError:
                        pass
                except asyncio.TimeoutError:
                    logger.error("❌ استعلام القنوات > 10s")
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error("❌ خطأ في auto_publish: %s", e)
                    await asyncio.sleep(60)
        finally:
            await BackgroundTasks.shutdown_auto_publish()

    @staticmethod
    async def shutdown_auto_publish(timeout: float = 5.0) -> None:
        active = BackgroundTasks._auto_publish_tasks
        if not active:
            return
        tasks = list(active.values())
        for t in tasks:
            if not t.done():
                t.cancel()
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True),
                timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("⏱️ shutdown_auto_publish: مهلة")
        except Exception as e:
            logger.debug("shutdown_auto_publish: %s", e)
        active.clear()

    @staticmethod
    async def auto_backup() -> None:
        await asyncio.sleep(60)
        try:
            await BackgroundTasks._do_backup()
        except Exception as e:
            logger.error("❌ Initial backup failed: %s", e)
        while True:
            await asyncio.sleep(86400)
            try:
                await BackgroundTasks._do_backup()
            except Exception as e:
                logger.error("❌ Backup error: %s", e)

    @staticmethod
    async def _do_backup(force: bool = False) -> bool:
        t_start = time.monotonic()
        try:
            if not force and not await DB.get_auto_backup():
                logger.debug("⏭️ _do_backup: auto_backup معطّل")
                return False

            PATHS.BACKUPS.mkdir(parents=True, exist_ok=True)
            backup_file = (
                PATHS.BACKUPS /
                f"backup_{TimeUtils.utc_now().strftime('%Y%m%d_%H%M%S')}.db"
            )

            success = False
            t_backup = time.monotonic()

            if hasattr(DB, "backup_database"):
                try:
                    success = await asyncio.wait_for(
                        DB.backup_database(backup_file),
                        timeout=_BACKUP_TIMEOUT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    logger.error(
                        "❌ DB.backup_database timeout بعد %.0fs "
                        "(pg_dump/dump معلّق؟)",
                        _BACKUP_TIMEOUT_SECONDS)
                    success = False
                except Exception as e:
                    logger.warning("⚠️ DB.backup_database فشل: %s", e)
                    success = False

            if (not success
                    and getattr(DB, "DB_TYPE", "sqlite") == "sqlite"):
                try:
                    def _backup_sync():
                        import os as os_sync
                        import sqlite3 as sqlite3_sync

                        # A failed primary backup may have left a partial file.
                        # The fallback always starts from a fresh destination.
                        backup_file.unlink(missing_ok=True)
                        source = sqlite3_sync.connect(str(PATHS.DB))
                        try:
                            dest = sqlite3_sync.connect(str(backup_file))
                            try:
                                with dest:
                                    source.backup(dest)
                            finally:
                                dest.close()
                        finally:
                            source.close()

                        # SQLite backups contain the full database; reject an
                        # empty artifact and restrict it before reporting success.
                        if (not backup_file.is_file()
                                or backup_file.stat().st_size <= 0):
                            raise RuntimeError("SQLite backup output is missing or empty")
                        if os_sync.name == "posix":
                            os_sync.chmod(backup_file, 0o600)

                    await asyncio.to_thread(_backup_sync)
                    success = True
                except Exception as e:
                    try:
                        backup_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                    logger.error("❌ SQLite backup failed: %s", e)
                    success = False

            backup_elapsed = time.monotonic() - t_backup

            if not success:
                logger.error(
                    "❌ فشل النسخ الاحتياطي بعد %.2fs | "
                    "db_type=%s | timeout=%.0fs | file=%s",
                    backup_elapsed,
                    getattr(DB, "DB_TYPE", "?"),
                    _BACKUP_TIMEOUT_SECONDS,
                    backup_file.name,
                )
                return False

            # A backend must not report success without a usable artifact.
            if (not backup_file.is_file()
                    or backup_file.stat().st_size <= 0):
                logger.error(
                    "❌ backup backend returned success without a valid file: %s",
                    backup_file.name)
                try:
                    backup_file.unlink(missing_ok=True)
                except OSError:
                    pass
                return False

            try:
                await DB.set_setting(
                    'last_backup', TimeUtils.sql_iso())
            except Exception as e:
                logger.warning("⚠️ فشل حفظ last_backup: %s", e)

            cleanup_count = 0
            t_cleanup = time.monotonic()
            try:
                def _cleanup_old_backups() -> int:
                    backups = sorted(
                        PATHS.BACKUPS.glob("backup_*.db"),
                        key=lambda x: x.stat().st_mtime,
                        reverse=True)
                    removed = 0
                    max_backups = getattr(CONFIG, 'MAX_BACKUPS', 5)
                    for old in backups[max_backups:]:
                        try:
                            old.unlink()
                            removed += 1
                        except Exception:
                            pass
                    return removed
                cleanup_count = await asyncio.to_thread(
                    _cleanup_old_backups)
            except Exception as _ce:
                logger.debug("cleanup old backups: %s", _ce)

            cleanup_elapsed = time.monotonic() - t_cleanup
            total_elapsed = time.monotonic() - t_start

            logger.info(
                "✅ نسخة احتياطية: %s | backup=%.2fs | "
                "cleanup=%.3fs (%d محذوف) | total=%.2fs",
                backup_file.name,
                backup_elapsed,
                cleanup_elapsed,
                cleanup_count,
                total_elapsed,
            )
            return True
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("❌ _do_backup: %s", e, exc_info=True)
            return False

    @staticmethod
    async def reminders(bot) -> None:
        while True:
            await asyncio.sleep(3600)

            # ─── subscription reminders (isolated) ───
            try:
                if hasattr(DB, "send_subscription_reminders"):
                    async def send_impl(user_id, days_left, lang):
                        try:
                            text = await get_text(
                                lang, 'reminder_subscription_expires',
                                days=days_left)
                            if text == 'reminder_subscription_expires':
                                text = f"⚠️ اشتراكك سينتهي بعد {days_left} يوم"
                            result = await safe_send(bot, user_id, text)
                            return result is not None
                        except Exception:
                            return False
                    stats = await DB.send_subscription_reminders(send_impl)
                    if isinstance(stats, dict) and stats.get('sent', 0) > 0:
                        logger.info(
                            f"📨 Reminders (subscription): "
                            f"تم إرسال {stats['sent']}"
                        )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("❌ Reminders (subscription): %s", e)

            # ─── 🆕 v7.10.25 FIX: daily reminders (isolated) ───
            try:
                if hasattr(DB, "send_daily_reminders"):
                    async def daily_impl(user_id, lang):
                        try:
                            text = await get_text(
                                lang, 'daily_stats_message')
                            if text == 'daily_stats_message':
                                text = "📊 تقريرك اليومي جاهز! راجع /channels"
                            result = await safe_send(bot, user_id, text)
                            return result is not None
                        except Exception:
                            return False
                    daily_stats = await DB.send_daily_reminders(daily_impl)
                    if isinstance(daily_stats, dict) and daily_stats.get('sent', 0) > 0:
                        logger.info(
                            f"📨 Reminders (daily): "
                            f"تم إرسال {daily_stats['sent']}"
                        )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("❌ Reminders (daily): %s", e)

            # ─── 🆕 v7.10.25 FIX: weekly reminders (isolated) ───
            try:
                if hasattr(DB, "send_weekly_reminders"):
                    async def weekly_impl(user_id, lang):
                        try:
                            text = await get_text(
                                lang, 'weekly_report_message')
                            if text == 'weekly_report_message':
                                text = "📈 تقريرك الأسبوعي جاهز!"
                            result = await safe_send(bot, user_id, text)
                            return result is not None
                        except Exception:
                            return False
                    weekly_stats = await DB.send_weekly_reminders(weekly_impl)
                    if isinstance(weekly_stats, dict) and weekly_stats.get('sent', 0) > 0:
                        logger.info(
                            f"📨 Reminders (weekly): "
                            f"تم إرسال {weekly_stats['sent']}"
                        )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("❌ Reminders (weekly): %s", e)

    @staticmethod
    async def heartbeat(bot) -> None:
        while True:
            await asyncio.sleep(CONFIG.HEARTBEAT_INTERVAL)
            try:
                ram = get_ram_usage()
                msg = (
                    f"💓 <b>Heartbeat</b>\n\n"
                    f"🕐 <code>{TimeUtils.mecca_iso()}</code>\n"
                    f"💾 RAM: <b>{ram['percent']}%</b>")
                log_channel = await DB.get_log_channel()
                try:
                    if log_channel:
                        await safe_send(
                            bot, log_channel, msg, parse_mode='HTML')
                    else:
                        await safe_send(
                            bot, CONFIG.PRIMARY_OWNER_ID, msg,
                            parse_mode='HTML')
                except Exception as e:
                    logger.error("❌ فشل إرسال heartbeat: %s", e)
            except Exception as e:
                logger.error("❌ Heartbeat error: %s", e)

    @staticmethod
    async def flush_usage_periodically() -> None:
        while True:
            await asyncio.sleep(_USAGE_FLUSH_INTERVAL)
            await _flush_usage_updates()

    @staticmethod
    async def expire_subscriptions() -> None:
        while True:
            await asyncio.sleep(3600)
            try:
                await DB.expire_expired_subscriptions()
            except Exception as e:
                logger.error("❌ Expire subs: %s", e)

    @staticmethod
    async def sync_admins_periodically(bot) -> None:
        await asyncio.sleep(180)
        while True:
            try:
                if not hasattr(DB, "sync_group_admins"):
                    await asyncio.sleep(7200)
                    continue
                groups = await asyncio.wait_for(
                    DB.fetchall(
                        "SELECT chat_id FROM bot_groups WHERE banned=0"),
                    timeout=15)
                if not groups:
                    await asyncio.sleep(7200)
                    continue
                semaphore = asyncio.Semaphore(3)
                updated_count = 0

                async def sync_one(group_row):
                    nonlocal updated_count
                    async with semaphore:
                        try:
                            chat_id = (group_row['chat_id']
                                       if isinstance(group_row, dict)
                                       else group_row[0])
                            admin_ids = await BackgroundTasks._get_admin_ids_cached(
                                bot, chat_id)
                            if admin_ids:
                                await DB.sync_group_admins(chat_id, admin_ids)
                                updated_count += 1
                            await asyncio.sleep(1.0)
                        except Exception as e:
                            logger.debug("Sync admins %s: %s", group_row, e)

                await asyncio.gather(
                    *[sync_one(g) for g in groups],
                    return_exceptions=True)
                logger.info(
                    "✅ تم تحديث مشرفي %d/%d مجموعة",
                    updated_count, len(groups))
            except asyncio.TimeoutError:
                logger.error("❌ استعلام المجموعات > 15s")
            except Exception as e:
                logger.error("❌ Sync admins: %s", e)
            await asyncio.sleep(7200)

    @staticmethod
    async def expire_penalties_periodically() -> None:
        while True:
            await asyncio.sleep(60)
            try:
                await DB.expire_penalties()
            except Exception as e:
                logger.error("❌ Expire penalties: %s", e)

    @staticmethod
    async def cleanup_old_data() -> None:
        while True:
            await asyncio.sleep(3600)
            try:
                await _security_stats_cache.clear()
                await _auth_cache_smart.clear()
                await _auth_neg_cache.clear()
                _banned_words_cache.clear()
                _banned_words_cache_time.clear()
                _auto_reply_cache.clear()
                BackgroundTasks._group_admins_cache.clear()
                BackgroundTasks._group_admins_access_count.clear()
                _security_settings_cache.clear()
                _sec_settings_neg_cache.clear()
                _bot_perms_cache.clear()
                global _pg_activity_cache
                _pg_activity_cache = (None, 0.0)
                now_mono = time.monotonic()
                if _security_settings_cache:
                    stale = [
                        k for k, (ts, _) in _security_settings_cache.items()
                        if now_mono - ts > _SEC_SETTINGS_TTL * _SEC_SETTINGS_STALE_MULT
                    ]
                    for k in stale:
                        _security_settings_cache.pop(k, None)
                async with _banned_words_locks_guard:
                    to_remove = [
                        cid for cid, lk in _banned_words_locks.items()
                        if not lk.locked()
                    ]
                    for cid in to_remove:
                        _banned_words_locks.pop(cid, None)
                logger.info("✅ تم تنظيف الكاش المؤقت")
            except Exception as e:
                logger.error("❌ فشل تنظيف الكاش: %s", e)
            try:
                cutoff_30 = TimeUtils.utc_now() - timedelta(days=30)
                cutoff_60 = TimeUtils.utc_now() - timedelta(days=60)
                cutoff_90 = TimeUtils.utc_now() - timedelta(days=90)
                await DB.execute(
                    "DELETE FROM admin_logs WHERE created_at < ?",
                    (cutoff_30,))
                await DB.execute(
                    "DELETE FROM user_penalties WHERE created_at < ?",
                    (cutoff_60,))
                await DB.execute(
                    "DELETE FROM payment_logs WHERE created_at < ?",
                    (cutoff_90,))
                # Keep completed payment notices for support/audit. Pending,
                # processing and dead-letter rows remain recoverable/visible.
                await DB.execute(
                    "DELETE FROM payment_notification_outbox "
                    "WHERE status = 'sent' AND sent_at < ?",
                    (cutoff_90,))
                logger.info("✅ تم تنظيف البيانات القديمة")
            except Exception as e:
                logger.error("❌ فشل تنظيف قاعدة البيانات: %s", e)

# ═══════════════════════════════════════════════════════════════════════════
# 18. Warmup
# ═══════════════════════════════════════════════════════════════════════════

def _spawn_warmup_task(coro, label: str = "warmup"):
    try:
        task = asyncio.create_task(coro)
    except Exception as e:
        logger.debug("spawn %s: %s", label, e)
        try:
            coro.close()
        except Exception:
            pass
        return None
    try:
        task.set_name(label)
    except Exception:
        pass
    _warmup_bg_tasks.add(task)

    def _cleanup(t):
        _warmup_bg_tasks.discard(t)
        try:
            if not t.cancelled():
                exc = t.exception()
                if exc:
                    logger.error("❌ warmup task %s: %s", label, exc)
        except Exception:
            pass
    task.add_done_callback(_cleanup)
    return task


async def _bg_warmup_db_words() -> None:
    try:
        if hasattr(DB, 'get_banned_words'):
            db_words = await asyncio.wait_for(
                DB.get_banned_words(-1), timeout=8)
            logger.info(
                "🔥 Background warmup: %d كلمة محظورة من DB",
                len(db_words or []))
    except Exception as e:
        logger.debug("bg_warmup db_words: %s", e)


async def warmup_all() -> Dict[str, Any]:
    result = {
        'translations_loaded': 0, 'buttons_loaded': 0,
        'banned_words_loaded': 0, 'db_banned_words_loaded': 0,
        'replies_loaded': 0, 'total_ms': 0,
    }
    t_start = time.monotonic()
    try:
        result['translations_loaded'] = await asyncio.to_thread(
            TranslationManager.preload_all)
        result['buttons_loaded'] = await asyncio.to_thread(
            KeyboardFactory.preload_all)
        try:
            words = await asyncio.wait_for(
                _get_global_words_cached(), timeout=2)
            result['banned_words_loaded'] = len(words)
        except Exception as e:
            logger.debug("warmup banned_words: %s", e)
        try:
            _spawn_warmup_task(
                _bg_warmup_db_words(), label="db_words")
        except Exception as e:
            logger.debug("spawn bg_warmup_db_words: %s", e)
        result['replies_loaded'] = (
            len(_REPLIES_FROM_FILE) if _REPLIES_FROM_FILE else 0)
    except Exception as e:
        logger.error("❌ Warmup error: %s", e, exc_info=True)
    result['total_ms'] = int((time.monotonic() - t_start) * 1000)
    logger.info(
        "🔥 Warmup: %d لغة + %d أزرار + %d كلمة (utils) + "
        "%d رد — %dms (DB words in background)",
        result['translations_loaded'],
        result['buttons_loaded'],
        result['banned_words_loaded'],
        result['replies_loaded'],
        result['total_ms'])
    return result

# ═══════════════════════════════════════════════════════════════════════════
# 19. خادم الويب
# ═══════════════════════════════════════════════════════════════════════════

_telegram_app = None

_NON_RETRYABLE_WEBHOOK_ERRORS = frozenset({
    "updateparseerror", "updateerror", "telegramerror",
    "jsondecodeerror", "typeerror", "valueerror", "keyerror",
    "attributeerror", "indexerror",
})


# Durable webhook inbox:
# - Persist the raw Telegram update before returning HTTP 200.
# - A unique update_id makes Telegram retries idempotent.
# - A background worker claims and processes committed rows.
# - Handler failures are tracked by ErrorHandler and rescheduled for retry.
async def webhook_handler(request):
    """Persist Telegram updates before acknowledging them to Telegram."""
    expected_secret = getattr(CONFIG, 'WEBHOOK_SECRET', None)
    if expected_secret:
        received = request.headers.get(
            "X-Telegram-Bot-Api-Secret-Token", "")
        if received != expected_secret:
            logger.warning(
                "⛔ webhook secret mismatch from %s", request.remote)
            return web.Response(status=403, text="Forbidden")
    if _telegram_app is None or not hasattr(_telegram_app, 'bot'):
        logger.error("❌ Telegram app not initialized")
        return web.Response(status=503, text="Service Unavailable")
    persistence_started = False
    try:
        raw_ct = request.content_type or ''
        ct = raw_ct.split(';')[0].strip().lower()
        if ct != 'application/json':
            logger.warning("⚠️ Webhook non-JSON content: %r", raw_ct)
            return web.Response(status=400, text="Bad Request")

        data = await request.json()
        if not isinstance(data, dict):
            return web.Response(status=400, text="Bad Request")
        update_obj = Update.de_json(data, _telegram_app.bot)
        if update_obj is None:
            return web.Response(status=200, text="OK")

        update_id = getattr(update_obj, "update_id", None)
        if isinstance(update_id, bool) or not isinstance(update_id, int):
            logger.warning("Webhook update has no valid update_id")
            return web.Response(status=400, text="Bad Request")

        # Acknowledge only after the durable insert commits. Duplicate IDs are
        # idempotent, including updates already completed or awaiting retry.
        persistence_started = True
        inserted = await webhook_inbox.enqueue_update(DB, update_id, data)
        if not inserted:
            logger.debug("Webhook duplicate safely acknowledged: %s", update_id)
        return web.Response(status=200, text="OK")
    except Exception as e:
        err_type = type(e).__name__.lower()
        err_msg = str(e)[:200]
        if (not persistence_started
                and any(k in err_type for k in _NON_RETRYABLE_WEBHOOK_ERRORS)):
            logger.warning(
                "⚠️ Webhook non-retryable [%s]: %s", err_type, err_msg)
            return web.Response(status=200, text="OK")
        logger.error(
            "❌ Webhook persistence error [%s]: %s",
            err_type, err_msg, exc_info=True)
        # Telegram must retry if durable persistence did not succeed.
        return web.Response(status=500, text="Internal Error")


async def _health_handler(request):
    if _is_health_ready():
        return web.Response(text="OK", status=200)
    return web.Response(text="Booting", status=503)


async def setup_webhook(app, port: int):
    global _telegram_app
    _telegram_app = app
    web_app = web.Application()
    web_app.router.add_get('/health', _health_handler)
    web_app.router.add_get('/', lambda r: web.Response(
        text="🌿 Relax Manager"))
    web_app.router.add_post(f"/{CONFIG.TOKEN}", webhook_handler)
    web_app.router.add_get('/{tail:.*}', lambda r: web.Response(
        text="OK", status=200))
    web_app.router.add_post('/{tail:.*}', lambda r: web.Response(
        text="OK", status=200))
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    try:
        runner.site = site
        runner.tcp_site = site
    except Exception as _e:
        logger.debug("تعذّر إرفاق site: %s", _e)
    logger.info("✅ Webhook on port %d", port)
    return runner

# ═══════════════════════════════════════════════════════════════════════════
# 20. معالج الأخطاء
# ═══════════════════════════════════════════════════════════════════════════

class ErrorHandler:
    @staticmethod
    async def handle_error(update: Update,
                           context: ContextTypes.DEFAULT_TYPE) -> None:
        # PTB routes handler exceptions here and may then return normally from
        # Application.process_update(); mark the current durable update first.
        try:
            webhook_inbox.mark_current_update_failed(update, context.error)
        except Exception:
            logger.exception("Could not mark webhook update handler failure")
        try:
            error_msg = str(context.error)
            try:
                METRICS.record_error(
                    type(context.error).__name__ if context.error
                    else "Unknown",
                    error_msg[:200])
            except Exception:
                pass
            if update:
                logger.error(
                    "❌ خطأ في التحديث %s: %s",
                    update.update_id, context.error, exc_info=True)
            else:
                logger.error("❌ خطأ: %s", context.error, exc_info=True)
            try:
                log_channel = await DB.get_log_channel()
                if log_channel:
                    short_msg = (
                        f"❌ <b>خطأ في البوت</b>\n\n"
                        f"📝 <code>{html.escape(error_msg[:300])}</code>\n"
                        f"🕐 {TimeUtils.mecca_iso()}")
                    if update and update.effective_user:
                        short_msg += f"\n👤 {update.effective_user.id}"
                    await safe_send(
                        context.bot, log_channel, short_msg,
                        parse_mode='HTML')
            except Exception:
                pass
        except Exception:
            try:
                print(f"CRITICAL ErrorHandler failure: {context.error}",
                      file=sys.stderr)
            except Exception:
                pass

# ═══════════════════════════════════════════════════════════════════════════
# 21. SECURITY_TOGGLE_MAP + NEW_SECURITY_DEFAULTS + _DEFAULT_SECURITY_SETTINGS
# ═══════════════════════════════════════════════════════════════════════════

SECURITY_TOGGLE_MAP: Dict[str, str] = {
    "links": "delete_links",
    "mentions": "mentions",
    "forward": "delete_forwarded",
    "video": "delete_videos",
    "audio": "delete_audio",
    "anim": "delete_animation",
    "doc": "delete_documents",
    "sticker": "delete_stickers",
    "service": "delete_service",
    "poll": "delete_polls",
    "game": "delete_games",
    "voice": "delete_voice",
    "videonote": "delete_video_note",
    "nsfw": "nsfw_enabled",
    "at_channel": "delete_at_channel",
    "tg_scheme": "delete_tg_scheme",
    "button_links": "delete_button_links",
    "emails": "delete_emails",
    "protected_any": "delete_protected_any",
    "postbot": "delete_postbot_pattern",
    "flood": "antiflood_enabled",
    "slow": "slow_mode",
    "night": "night_mode_enabled",
    "welcome": "welcome_enabled",
    "goodbye": "goodbye_enabled",
    "approve_join": "auto_approve_join",
    "reject_join": "auto_reject_join",
    "banned_words": "delete_banned_words",
    "warn": "warn_enabled",
}

NEW_SECURITY_DEFAULTS: Dict[str, int] = {
    "delete_at_channel": 0,
    "delete_tg_scheme": 1,
    "delete_button_links": 1,
    "delete_emails": 0,
    "delete_protected_any": 0,
    "delete_postbot_pattern": 0,
}

_DEFAULT_SECURITY_SETTINGS: Dict[str, Any] = {
    "delete_at_channel": 0,
    "delete_tg_scheme": 1,
    "delete_button_links": 1,
    "delete_emails": 0,
    "delete_protected_any": 0,
    "delete_postbot_pattern": 0,
    "delete_links": 0,
    "mentions": 0,
    "delete_forwarded": 0,
    "delete_videos": 0,
    "delete_audio": 0,
    "delete_voice": 0,
    "delete_animation": 0,
    "delete_documents": 0,
    "delete_stickers": 0,
    "delete_service": 0,
    "delete_polls": 0,
    "delete_games": 0,
    "delete_video_note": 0,
    "delete_photos": 0,
    "delete_protected_forward": 0,
    "delete_banned_words": 0,
    "slow_mode": 0,
    "slow_mode_seconds": 5,
    "welcome_enabled": 0,
    "welcome_text": "مرحباً {user} في {chat} 🤍",
    "goodbye_enabled": 0,
    "goodbye_text": "وداعاً {user} 👋",
    "auto_approve_join": 0,
    "auto_reject_join": 0,
    "warn_enabled": 0,
    "max_warnings": 3,
    "warn_penalty": "mute",
    "warn_penalty_duration": 3600,
    "warn_default_duration": 0,
    "violation_strikes": 3,
    "violation_duration": 60,
    "violation_penalty": "mute",
    "violation_penalty_explicit": 0,
    "violation_penalty_duration": 3600,
    "antiflood_enabled": 0,
    "antiflood_messages": 5,
    "antiflood_seconds": 10,
    "antiflood_penalty": "mute",
    "antiflood_penalty_duration": 3600,
    "night_mode_enabled": 0,
    "night_mode_start": "23:00",
    "night_mode_end": "06:00",
    "night_mode_action": "mute",
    "night_mode_action_duration": 3600,
    "nsfw_enabled": 0,
    "nsfw_threshold": 0.7,
    "nsfw_filter": 0,
    "mute_default_duration": 3600,
    "ban_default_duration": 0,
    "restrict_default_duration": 1800,
    "enable_timed_penalties": 1,
    "auto_remove_penalties": 1,
    "auto_penalty": "mute",
    "auto_mute_duration": 3600,
    "delete_penalty": "mute",
    "delete_penalty_duration": 0,
    "delete_penalty_messages": 0,
    "max_message_length": 0,
}

# ═══════════════════════════════════════════════════════════════════════════
# 22. Security Bridge
# ═══════════════════════════════════════════════════════════════════════════

_detector_imports: Optional[Dict[str, Any]] = None
_detector_import_lock = threading.Lock()
_detector_import_async_lock: Optional[asyncio.Lock] = None


def _do_import_detectors() -> Dict[str, Any]:
    _mod = None
    for _path in (
        "handlers_message_detectors",
        "handlers.handlers_message_detectors",
        ".handlers_message_detectors",
    ):
        try:
            if _path.startswith("."):
                from importlib import import_module
                _m = import_module(_path, package=__package__ or None)
            else:
                from importlib import import_module
                _m = import_module(_path)
            _mod = {
                "MessageContext": getattr(_m, "_MessageContext", None),
                "contains_at_channel": getattr(
                    _m, "_contains_at_channel", None),
                "contains_email": getattr(_m, "_contains_email", None),
                "contains_tg_scheme": getattr(
                    _m, "_contains_tg_scheme", None),
                "is_postbot_pattern": getattr(
                    _m, "_is_postbot_pattern", None),
                "postbot_pattern_confidence": getattr(
                    _m, "_postbot_pattern_confidence", None),
                "extract_button_context": getattr(
                    _m, "_extract_button_context", None),
                "analyze_message_full": getattr(
                    _m, "analyze_message_full", None),
            }
            break
        except ImportError:
            continue
        except Exception as e:
            logger.debug("import %s: %s", _path, e)
            continue
    if _mod:
        logger.info("✅ Security Bridge: تم ربط handlers_message_detectors")
    else:
        logger.warning(
            "⚠️ Security Bridge: handlers_message_detectors غير متاح — "
            "تعطيل الفحوص المتقدمة")
        _mod = {}
    return _mod


def _lazy_import_detectors() -> Dict[str, Any]:
    global _detector_imports
    if _detector_imports is not None:
        return _detector_imports
    with _detector_import_lock:
        if _detector_imports is not None:
            return _detector_imports
        _detector_imports = _do_import_detectors()
        return _detector_imports


async def _lazy_import_detectors_async() -> Dict[str, Any]:
    global _detector_imports, _detector_import_async_lock
    if _detector_imports is not None:
        return _detector_imports
    if _detector_import_async_lock is None:
        _detector_import_async_lock = asyncio.Lock()
    async with _detector_import_async_lock:
        if _detector_imports is not None:
            return _detector_imports
        _detector_imports = await asyncio.to_thread(_do_import_detectors)
        return _detector_imports


async def get_security_settings(chat_id: int) -> Dict[str, Any]:
    """جلب إعدادات الأمان (schema-aligned, typed loop, dual cache)."""
    now = time.monotonic()

    cached = _security_settings_cache.get(chat_id)
    if cached is not None and now - cached[0] < _SEC_SETTINGS_TTL:
        return dict(cached[1])

    neg_at = _sec_settings_neg_cache.get(chat_id)
    if neg_at is not None and now - neg_at < _SEC_SETTINGS_NEGATIVE_TTL:
        return dict(_DEFAULT_SECURITY_SETTINGS)

    settings: Dict[str, Any] = dict(_DEFAULT_SECURITY_SETTINGS)

    row_dict: Dict[str, Any] = {}
    db_ok = False
    db_getter = getattr(DB, "get_security_settings", None)
    if callable(db_getter):
        try:
            raw = await asyncio.wait_for(db_getter(chat_id), timeout=3.0)
            if isinstance(raw, dict):
                row_dict = raw
            elif raw is not None:
                try:
                    row_dict = dict(raw)
                except (TypeError, ValueError):
                    try:
                        row_dict = {k: raw[k] for k in raw.keys()}
                    except Exception:
                        row_dict = {}
            db_ok = True
        except asyncio.TimeoutError:
            logger.warning(
                "🐌 get_security_settings(%s): timeout 3s", chat_id)
        except Exception as e:
            logger.debug("DB.get_security_settings(%s): %s", chat_id, e)

    if not row_dict and not db_ok:
        try:
            exists = await asyncio.wait_for(
                DB.fetchval(
                    "SELECT 1 FROM group_security "
                    "WHERE chat_id = ? LIMIT 1",
                    (chat_id,), default=None),
                timeout=2.0)
            if exists is not None:
                row = await asyncio.wait_for(
                    DB.fetchone(
                        "SELECT * FROM group_security WHERE chat_id = ?",
                        (chat_id,)),
                    timeout=3.0)
                if row is not None:
                    row_dict = _row_to_dict(row) or {}
                    db_ok = True
            else:
                logger.debug(
                    "get_security_settings(%s): صف غير موجود "
                    "(SELECT 1 → None)", chat_id)
        except asyncio.TimeoutError:
            logger.warning(
                "🐌 group_security fallback(%s): timeout", chat_id)
        except Exception as e:
            logger.debug(
                "get_security_settings fallback(%s): %s", chat_id, e)

    for key, default_val in list(settings.items()):
        if key not in row_dict:
            continue
        raw_val = row_dict[key]
        if raw_val is None:
            continue
        try:
            if isinstance(default_val, bool):
                settings[key] = 1 if raw_val else 0
            elif isinstance(default_val, int):
                settings[key] = int(raw_val)
            elif isinstance(default_val, float):
                settings[key] = float(raw_val)
            else:
                settings[key] = str(raw_val)
        except (ValueError, TypeError):
            pass

    if not db_ok:
        if len(_sec_settings_neg_cache) >= _SEC_SETTINGS_NEG_MAX_SIZE:
            try:
                sorted_neg = sorted(
                    _sec_settings_neg_cache.items(),
                    key=lambda kv: kv[1])
                to_remove = max(1, len(sorted_neg) // 4)
                for k, _ in sorted_neg[:to_remove]:
                    _sec_settings_neg_cache.pop(k, None)
            except Exception as _e:
                logger.debug("neg_cache prune: %s", _e)
        _sec_settings_neg_cache[chat_id] = now

    if len(_security_settings_cache) >= _SEC_SETTINGS_MAX_SIZE:
        try:
            sorted_items = sorted(
                _security_settings_cache.items(),
                key=lambda kv: kv[1][0])
            to_remove = len(sorted_items) // 4
            for k, _ in sorted_items[:to_remove]:
                _security_settings_cache.pop(k, None)
        except Exception as _e:
            logger.debug("cache cleanup: %s", _e)

    _security_settings_cache[chat_id] = (now, settings)
    if db_ok:
        _sec_settings_neg_cache.pop(chat_id, None)
    return dict(settings)


def invalidate_security_settings_cache(chat_id: Optional[int] = None) -> None:
    if chat_id is None:
        _security_settings_cache.clear()
        _sec_settings_neg_cache.clear()
    else:
        _security_settings_cache.pop(chat_id, None)
        _sec_settings_neg_cache.pop(chat_id, None)


def _try_detector_call(fn, text: str, **extra_kwargs) -> Any:
    if fn is None or not text:
        return False
    try:
        return fn(text, already_normalized=True, **extra_kwargs)
    except TypeError as e:
        err_msg = str(e)
        if ("already_normalized" not in err_msg
                and "unexpected keyword" not in err_msg):
            logger.debug("detector TypeError (not kwargs): %s", e)
            return False
        try:
            return fn(text, **extra_kwargs)
        except Exception as e2:
            logger.debug("detector call fallback: %s", e2)
            return False
    except Exception as e:
        logger.debug("detector call: %s", e)
        return False


async def should_delete_by_security(message: Any, ctx: Any = None):
    try:
        chat = getattr(message, "chat", None)
        if chat is None:
            return False, None
        if getattr(chat, "type", "") == "private":
            return False, None
        chat_id = chat.id
        settings = await get_security_settings(chat_id)
        det = await _lazy_import_detectors_async()
        if ctx is None:
            MessageContext = det.get("MessageContext")
            if MessageContext is None:
                return False, None
            try:
                ctx = MessageContext(message)
            except Exception as e:
                logger.debug("MessageContext build: %s", e)
                return False, None
        normalized = getattr(ctx, "normalized_text", "") or ""

        if settings.get("delete_at_channel", 0):
            if _try_detector_call(det.get("contains_at_channel"), normalized):
                return True, "at_channel"

        if settings.get("delete_tg_scheme", 0):
            if _try_detector_call(det.get("contains_tg_scheme"), normalized):
                return True, "tg_scheme"

        if settings.get("delete_button_links", 0):
            button_urls = getattr(ctx, "button_link_urls", None) or []
            if button_urls:
                return True, "button_links"

        if settings.get("delete_emails", 0):
            if _try_detector_call(det.get("contains_email"), normalized):
                return True, "email"

        if settings.get("delete_protected_any", 0):
            is_protected = bool(getattr(ctx, "is_protected", False))
            is_forwarded = bool(getattr(ctx, "is_forwarded", False))
            if is_protected and is_forwarded:
                return True, "protected_forwarded"

        if settings.get("delete_postbot_pattern", 0):
            button_count = int(getattr(ctx, "button_count", 0) or 0)
            button_urls = list(getattr(ctx, "button_urls", None) or [])
            fn_conf = det.get("postbot_pattern_confidence")
            if fn_conf is not None and normalized:
                try:
                    confidence = fn_conf(
                        normalized, button_count=button_count,
                        button_urls=button_urls, already_normalized=True)
                    if confidence >= 6:
                        return True, f"postbot_pattern:{confidence}"
                except TypeError:
                    try:
                        confidence = fn_conf(
                            normalized, button_count=button_count,
                            button_urls=button_urls)
                        if confidence >= 6:
                            return True, f"postbot_pattern:{confidence}"
                    except Exception as e:
                        logger.debug("postbot fallback: %s", e)
                except Exception as e:
                    logger.debug("postbot conf: %s", e)
            fn_pattern = det.get("is_postbot_pattern")
            if fn_pattern is not None and normalized and button_count >= 3:
                try:
                    if fn_pattern(
                        normalized, button_count=button_count,
                        button_urls=button_urls, already_normalized=True):
                        return True, "postbot_pattern"
                except TypeError:
                    try:
                        if fn_pattern(
                            normalized, button_count=button_count,
                            button_urls=button_urls):
                            return True, "postbot_pattern"
                    except Exception as e:
                        logger.debug("postbot fallback: %s", e)
                except Exception as e:
                    logger.debug("postbot pattern: %s", e)

        return False, None
    except Exception as e:
        logger.error("should_delete_by_security: %s", e, exc_info=True)
        return False, None


async def check_all_security(message: Any, bot: Any = None,
                              ctx: Any = None) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "action": "none", "reason": "", "source": "",
        "button_reason": None, "spam_score": 0.0,
        "spam_confidence": "none", "spam_layers": {},
        "spam_reasons": [],
    }
    try:
        should_del, reason = await should_delete_by_security(message, ctx)
        if should_del:
            result["action"] = "delete"
            result["reason"] = reason or "security_button"
            result["button_reason"] = reason
            result["source"] = "security_button"
            return result
    except Exception as e:
        logger.debug("check_all_security/buttons: %s", e)

    try:
        det = await _lazy_import_detectors_async()
        analyze_full = det.get("analyze_message_full")
        if analyze_full is None:
            return result
        verdict = analyze_full(message, bot=bot)
        if asyncio.iscoroutine(verdict):
            verdict = await verdict
        if verdict is None:
            logger.debug(
                "check_all_security: analyze_message_full رجع None")
            return result
        result["spam_score"] = float(getattr(verdict, "total_score", 0.0))
        result["spam_confidence"] = str(
            getattr(verdict, "confidence", "none"))
        result["spam_layers"] = dict(
            getattr(verdict, "layer_scores", {}) or {})
        layer_reasons = getattr(verdict, "layer_reasons", {}) or {}
        flat_reasons: List[str] = []
        for layer, reasons in layer_reasons.items():
            for r in reasons or []:
                flat_reasons.append(f"{layer}:{r}")
        result["spam_reasons"] = flat_reasons[:15]
        is_spam = bool(getattr(verdict, "is_spam", False))
        confidence = result["spam_confidence"]
        if is_spam:
            if confidence == "critical":
                result["action"] = "ban"
            elif confidence in ("very_high", "high"):
                result["action"] = "delete"
            else:
                result["action"] = "warn"
            result["reason"] = (
                f"spam:{confidence}:score={result['spam_score']}")
            result["source"] = "spam_engine"
    except Exception as e:
        logger.debug("check_all_security/spam: %s", e)
    return result

# ═══════════════════════════════════════════════════════════════════════════
# 23. ثوابت timeouts
# ═══════════════════════════════════════════════════════════════════════════

_PUBLISH_TIMEOUTS = {
    "read_timeout": 60.0,
    "write_timeout": 60.0,
    "connect_timeout": 30.0,
    "pool_timeout": 15.0,
}

# ═══════════════════════════════════════════════════════════════════════════
# 24. __all__
# ═══════════════════════════════════════════════════════════════════════════

__all__ = [
    'TimeUtils', 'TextUtils', 'RateLimiter', 'RATE_LIMITER',
    'PUBLISH_RATE_LIMITER', 'METRICS',
    'AutoReplyCache', 'TranslationManager', 'get_text',
    'UserState', 'StateManager', 'CB', 'KeyboardFactory',
    'get_banned_words_cached', 'invalidate_banned_words_cache',
    'invalidate_banned_words_cache_async',
    'get_min_publish_interval',
    'is_authorized_in_group', 'invalidate_auth_cache',
    'invalidate_auth_cache_async', 'check_bot_permissions',
    'invalidate_bot_perms_cache',
    'safe_send', 'get_ram_usage',
    '_check_telegram_latency', 'get_telegram_latency_text',
    'ban_user_by_id', 'unban_user_by_id',
    'PenaltyStrategy', 'BanPenalty', 'MutePenalty', 'KickPenalty',
    'WarnPenalty', 'RestrictPenalty', 'UnbanPenalty', 'PenaltyFactory',
    'apply_penalty', '_format_duration', '_penalty_t', '_PENALTY_I18N',
    'export_auto_replies', 'import_auto_replies', 'fetch_json_from_url',
    'load_replies_from_file', 'get_reply_from_file',
    'reload_replies_from_file',
    'BackgroundTasks', 'setup_webhook', 'webhook_handler', 'ErrorHandler',
    'SmartCache', 'warmup_all',
    '_normalize_unicode', '_normalize_word',
    'SECURITY_TOGGLE_MAP', 'NEW_SECURITY_DEFAULTS',
    '_DEFAULT_SECURITY_SETTINGS',
    '_row_to_dict',
    'get_security_settings', 'invalidate_security_settings_cache',
    'should_delete_by_security', 'check_all_security',
    '_lazy_import_detectors', '_lazy_import_detectors_async',
    '_PUBLISH_TIMEOUTS',
    '_handle_chat_migrated',
    '_CHAT_MIGRATION_TABLES',
    '_security_settings_cache', '_sec_settings_neg_cache',
    '_security_stats_cache',
    '_bot_perms_cache',
    '_CAPTION_MEDIA_TYPES',
    '_send_media',
    '_timeouts_for', '_TIMEOUT_FAST', '_TIMEOUT_SLOW',
    '_TEXT_LONG_THRESHOLD',
    '_warmup_bg_tasks',
    '_BACKUP_TIMEOUT_SECONDS',
    '_pg_activity_cache', '_PG_ACTIVITY_TTL',
    '_PG_ACTIVITY_QUERY_TIMEOUT',
    'trigger_auto_publish', 'get_publish_trigger_status',
    '_get_publish_trigger', '_publish_trigger',
    '_PUBLISH_SIGNAL_TIMEOUT_SECONDS',
    '_WEBHOOK_PROCESSED', '_WEBHOOK_INFLIGHT',
    '_WEBHOOK_PROCESSED_MAX', '_WEBHOOK_PROCESSED_TTL',
    '_webhook_lock',
]


# ═══════════════════════════════════════════════════════════════════════════
# 25. Managed Bots Extension Points (v5.7.0) — Documentation Only
# ═══════════════════════════════════════════════════════════════════════════
#
# 🎯 الغرض: توثيق عقد التكامل بين utils.py وميزة "مدير البوتات العامة".
#
# 📐 المبدأ المعماري:
#   utils.py = طبقة أدوات (Library Layer) — لا يعرف من يستخدمه.
#   managed_bots_*.py = طبقة تطبيق (Application Layer) — يستهلك utils.
#   الاتجاه أحادي: Application → Library (لا اعتماد عكسي).
#
# ✅ ما يستخدمه مدير البوتات من هذا الملف (Public API):
#
#   safe_send(bot, chat_id, text, reply_markup=None, parse_mode="HTML")
#       ↑ الإرسال الآمن — يعمل مع أي `bot` (Relax أو مُدار).
#       الاستخدام: managed_bots_runner.py → notify_manager(...)
#
#   TimeUtils.utc_iso() / .mecca_iso() / .utc_now()
#       ↑ طوابع زمنية موحّدة للـ JSON state.
#
#   RATE_LIMITER.acquire() / .report_429()
#       ↑ معدّل الإرسال المشترك — يقي كل البوتات من flood.
#
#   TranslationManager.get_text(lang, key, **kwargs)  [اختياري]
#       ↑ ترجمة رسائل مدير البوتات (لو أردت i18n).
#
# ❌ ما يجب أن لا يُضاف إلى هذا الملف (يفسد العزل):
#
#   ✗ MANAGED_BOTS: Dict[int, dict] = {}
#       → مكانه: managed_bots_storage.py (state ميزة، ليس أداة)
#
#   ✗ async def start_managed_bot(bid, token) -> bool
#       → مكانه: managed_bots_runner.py (منطق تشغيل)
#
#   ✗ MB_PANEL = "mb_panel"  في CB
#       → مكانه: handlers_managed_bots.py (namespace مستقل)
#
#   ✗ توسيع KeyboardFactory._NO_CHAT_ID_BUTTONS بـ "mb_*"
#       → لا يحتاج: لوحة المدير تبني InlineKeyboardMarkup مباشرة.
#
#   ✗ إضافة "managed_bots_menu" إلى KeyboardFactory._get_default_menus()
#       → لا يحتاج: القائمة مستقلة في handlers_managed_bots.py.
#
# 🧪 تحقّق من العزل (بعد التطبيق):
#
#   $ mv handlers/handlers_managed_bots.py /tmp/
#   $ mv managed_bots_runner.py managed_bots_storage.py /tmp/
#   $ python bot.py
#   ✅ يجب أن يعمل Relax Manager 100% بلا أخطاء استيراد
#      (زر "🎛️ مدير البوتات" يظهر لكن لا يستجيب — مقبول)
#
#   الأثر المتوقّع: صفر. هذه هي علامة التناسق المعماري.
#
# 📊 خريطة التكامل:
#
#   ┌─────────────────────────────────────────────────────────────┐
#   │  Relax Manager (main app)                                   │
#   │  ├── bot.py                 (start_all / stop_all hooks)    │
#   │  ├── handlers_command.py    (زر mb_panel ← سطر واحد)         │
#   │  └── utils.py               (← هذا الملف: صفر تعديل وظيفي)   │
#   ├─────────────────────────────────────────────────────────────┤
#   │  Managed Bots Layer (مُعزولة — يمكن حذفها بالكامل)          │
#   │  ├── managed_bots_storage.py    (JSON I/O ذري)              │
#   │  ├── managed_bots_runner.py     (start/stop/retry)          │
#   │  ├── handlers/handlers_managed_bots.py    (لوحة mb_*)        │
#   │  └── handlers/handlers_managed_public.py  (4 رسائل/بوت)      │
#   └─────────────────────────────────────────────────────────────┘
#
#   الاعتماد: ↓ فقط (Application → Library). لا عكس.
#
# ═══════════════════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════════════════
# LOAD BEACON — v7.10.29
# ═══════════════════════════════════════════════════════════════════════════

try:
    logger.info(
        "🛡️ utils.py v7.10.29 WEBHOOK-DEDUP loaded | "
        "🆕 FIX-WEBHOOK-DEDUP: webhook_handler → dedup + fire-and-forget "
        "(200 فوراً <50ms) | "
        "DEDUP: update_id + TTL=%.0fs + max=%d | "
        "IN-FLIGHT: Dict[update_id→Task] | "
        "🔒 يمنع Telegram retries من تنفيذ /audit_full 3-4 مرات | "
        "🔒 يحرّر GIL — /start يستجيب فوراً | "
        "FIX-SLOW-POOL-STORM: _get_semaphore_size=3 دائماً | "
        "FIX-SLOW-UPDATE-AR: _increment_usage_async fire-and-forget | "
        "MANAGED-BOTS: عقد تكامل موثّق (قسم 25) | "
        "FIX-METRIC-VISIBILITY: warning بدل debug في "
        "record_bot_metric | "
        "FIX-REMINDERS-INDEPENDENCE: 3×try/except مستقل | "
        "FIX-METRICS: record_bot_metric + _metrics_inc في "
        "_publish_single_channel | "
        "FIX-PD-1: event-triggered auto_publish (signal=%.0fs) | "
        "FIX-SLOWQ-3: _read_pg_activity (GROUP BY + cache %.0fs) | "
        "FIX-U1: _send_media warning uses `is None` | "
        "FIX-UB1: _do_backup cleanup via asyncio.to_thread | "
        "FIX-UB2: DB.backup_database timeout=%.0fs | "
        "FIX-BUG1c/d: _CAPTION_MEDIA_TYPES (%d types) | "
        "FIX-BUG2: bot_perms_cache=TTL(%ds, max=%d) | "
        "FIX-BUG3: pool_monitor=%ds | "
        "sec_defaults=%d keys | "
        "auth_cache=user_id-aware | "
        "Lang=%d | ChatMigrated=%d ops | ToggleMap=%d | "
        "Webhook=✅ DEDUP | Penalty=✅ | Publish=✅ | "
        "Metrics=✅ (DB + bot.py + CB) | "
        "Reminders=✅ (3× isolated) | "
        "ManagedBots=Documented (Section 25)",
        _WEBHOOK_PROCESSED_TTL,
        _WEBHOOK_PROCESSED_MAX,
        _PUBLISH_SIGNAL_TIMEOUT_SECONDS,
        _PG_ACTIVITY_TTL,
        _BACKUP_TIMEOUT_SECONDS,
        len(_CAPTION_MEDIA_TYPES),
        int(_BOT_PERMS_TTL), _BOT_PERMS_MAX_SIZE,
        int(BackgroundTasks.POOL_MONITOR_INTERVAL),
        len(_DEFAULT_SECURITY_SETTINGS),
        len(_AVAILABLE_LANGUAGES),
        len(_CHAT_MIGRATION_TABLES),
        len(SECURITY_TOGGLE_MAP),
    )
except Exception:
    pass
# FIX-RATELIMITER-LEAK-V5748

# FIX-DEFAULT-PENALTY-V5775
