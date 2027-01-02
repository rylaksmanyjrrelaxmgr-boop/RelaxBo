# penalty_default_mute_fixed
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
handlers_message.py - v7.18.63 (FIX-BWM-SUBSTRING + ANTIEVASION)
(متوافق مع detectors v4.1.3 + banned_words_manager v1.2.0 + group_log v1.4.0)
=============================================================================
🆕 v7.18.62 (FIX-BWM-SUBSTRING):

    🔴 FIX-BWM-SUBSTRING (CRITICAL):
        v7.18.61 حاول pre-compile 1888 regex pattern عند الإقلاع، لكن
        على 0.5 CPU (Render Starter) مع 10 managed bots يعملون بالتوازي
        → warmup timeout + GC pressure → BWM-MATCH-TIMEOUT 5s ما زال
        يحدث (شوهد في chat=-1003669001897 على v7.18.61:
        DIAG msg=159104 → 5.5s → BWM-MATCH-TIMEOUT words=1888 →
        handle_group: 9004ms، gc=507 دورات، GIL lag=2003ms).

        السبب الجذري:
          - 1888 pattern × ~3ms (Arabic regex + unicode) ≈ 5.6s
          - GC pressure من آلاف الكائنات (regex compiled)
          - 0.5 CPU لا يتحمّل compilation + managed_bots + auto_publish
          - warmup timeout 15s بلا فائدة إن CPU مشبع

        الحل:
          - استبدال regex تماماً بـ substring matching.
          - normalize(text) مرة واحدة، ثم فحص `bw in normalized_text`.
          - word-boundary check يدوي (isalnum) — يحافظ على السلوك.
          - 1888 كلمة × substring = ~1-20ms (بدل 5.6s).
          - لا compile، لا warmup، لا GC pressure.

        الأثر المتوقع: chat جديد = BWM-MATCH ~1-20ms (بدل 5s).
                     handle_group = 1.5-2s (بدل 9.0s).
                     GC pressure من BWM = 0.

        ملاحظة: warmup_banned_words_patterns أصبحت no-op (backward
        compatible مع bot.py الذي قد يستدعيها).

    ✅ محفوظ من v7.18.61: FIX-BWM-PREWARM (كـ no-op، backward compat)
    ✅ محفوظ من v7.18.60: FIX-PERM-AWARE-DELETE (CRITICAL)
    ✅ محفوظ من v7.18.59: FIX-BWM-REAL-PERF (normalize-once + patterns cached)
    ✅ محفوظ من v7.18.58: FIX-BWM-COLD-CACHE
    ✅ محفوظ من v7.18.57: FIX-BWM-ASYNC-DB-SPLIT
    ✅ محفوظ من v7.18.56: FIX-BWM-LOOP-BLOCKING
    ✅ محفوظ من v7.18.55: FIX-AUTOREPLY-ASYNCRUN + FIX-TRANSLATE-ASYNC-SAFE
    ✅ محفوظ من v7.18.54: FIX-AUTOREPLY-DB-THREAD
    ✅ محفوظ من v7.18.53: FIX-LITE-FALLBACK
    ✅ محفوظ من v7.18.52: FIX-CONTEXT-BLOCKING
    ✅ محفوظ من v7.18.51: FIX-POSTBOT-BLOCKING, FIX-TEXT-SCORE-SIZE-GUARD
    ✅ محفوظ من v7.18.50: FIX-TEXT-SCORE-BLOCKING, FIX-AUTOREPLY-BLOCKING,
                          FIX-BWM-BLOCKING, FIX-CONSTANTS
=============================================================================
"""

import asyncio
import logging
import time
import sys
print(f"██████ HANDLERS_MESSAGE LOADED FROM: {__file__} | v7.18.63-PROOF ██████", file=sys.stderr, flush=True)
import os
import re
import inspect
import ipaddress
import json
import threading
import functools
import concurrent.futures
from html import escape
from functools import partial
from typing import (
    Optional, Dict, Any, List, Tuple, Callable, Awaitable, DefaultDict,
)
from datetime import datetime, timezone
from urllib.parse import urlparse
from collections import defaultdict, deque, OrderedDict
from importlib import import_module

from telegram.error import BadRequest, Forbidden

from config import CONFIG
from database import DB, TimeUtils, internal_cache
from utils import (
    TextUtils, safe_send, is_authorized_in_group,
    apply_penalty, METRICS, get_text, StateManager, UserState,
    RateLimiter,
    get_banned_words_cached,
    get_reply_from_file,
    _increment_usage_async,
    TranslationManager,
)
from cache import settings_cache, posts_cache


logger = logging.getLogger(__name__)


# ═════════════════════════════════════════════════════════════════════
# v7.18.44 FIX-DB-PG-UNIFIED: كشف نوع قاعدة البيانات موحّداً
# ═════════════════════════════════════════════════════════════════════
def _db_type() -> str:
    """يعيد نوع قاعدة البيانات بحروف صغيرة (sqlite/postgres/mysql)."""
    try:
        t = getattr(DB, "DB_TYPE", None)
        if t:
            return str(t).strip().lower()
    except Exception:
        pass
    try:
        if bool(getattr(DB, "USE_POSTGRES", False)):
            return "postgres"
        if bool(getattr(DB, "USE_MYSQL", False)):
            return "mysql"
    except Exception:
        pass
    return "sqlite"


def _db_is_pg() -> bool:
    return _db_type() == "postgres"


def _db_is_mysql() -> bool:
    return _db_type() == "mysql"


def _pg_ph(n: int) -> str:
    """يعيد العنصر النائب رقم n ($1-based) لقواعد PG."""
    return f"${n}"


def _ph_list(count: int) -> str:
    """يعيد قائمة عناصر نائبة مفصولة بفواصل حسب نوع القاعدة."""
    if _db_is_pg():
        return ", ".join(_pg_ph(i + 1) for i in range(count))
    return ", ".join("?" for _ in range(count))


# ═════════════════════════════════════════════════════════════════════
# v7.18.48 FIX-LAG-2: مهلة كشف Spam للوسائط
# v7.18.50 FIX-CONSTANTS: ثوابت timeouts جديدة
# v7.18.51 FIX-POSTBOT: timeout لـ postbot pattern/confidence
# v7.18.52 FIX-CONTEXT-BLOCKING: timeout لبناء Context
# v7.18.53 FIX-LITE-FALLBACK: 5.0s بدلاً من 2.0s
# ═════════════════════════════════════════════════════════════════════
_SPAM_ASYNC_TIMEOUT: float = 1.0

_TEXT_SCORE_TIMEOUT_SEC: float = 1.5
_AUTOREPLY_DB_TIMEOUT_SEC: float = 3.0
_AUTOREPLY_FILE_TIMEOUT_SEC: float = 2.0
_BWM_TIMEOUT_SEC: float = 5.0

_POSTBOT_TEXT_MAX_CHARS: int = 2000
_POSTBOT_MIN_TEXT_CHARS: int = 20
_TEXT_SCORE_MAX_CHARS: int = 3000
_CONTEXT_BUILD_TIMEOUT_SEC: float = 5.0

# v7.18.61 FIX-BWM-PREWARM: timeout لـ pre-compile كل patterns
# v7.18.62: مُبقى للتوافق الرجعي فقط (لا يُستخدم فعلياً — substring match)
_BWM_WARMUP_TIMEOUT_SEC: float = 15.0


# ═════════════════════════════════════════════════════════════════════
# v7.18.56 FIX-BWM-LOOP-BLOCKING: ThreadPoolExecutor معزول لـ BWM
# v7.18.58 FIX-BWM-COLD-CACHE: max_workers=4 (بدل 1)
# ═════════════════════════════════════════════════════════════════════
_BWM_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=4,
    thread_name_prefix="bwm-worker",
)
_BWM_EXECUTOR_MAX_WORKERS = 4


def _get_bwm_executor() -> concurrent.futures.Executor:
    """يعيد executor BWM المخصص (معزول عن ThreadPool الافتراضي)."""
    return _BWM_EXECUTOR


# ═════════════════════════════════════════════════════════════════════
# v7.18.15 FIX-BWM-1: BannedWordsManager
# ═════════════════════════════════════════════════════════════════════

try:
    from handlers.messages import (
        BannedWordsManager,
        BannedScope,
        contains_banned_word as _bwm_contains,
        is_arabic_greeting as _bwm_is_greeting,
    )
    _HAS_BWM = True
    logger.info("✅ handlers_message: BannedWordsManager محمّل")
except ImportError:
    try:
        from .messages import (
            BannedWordsManager,
            BannedScope,
            contains_banned_word as _bwm_contains,
            is_arabic_greeting as _bwm_is_greeting,
        )
        _HAS_BWM = True
        logger.info(
            "✅ handlers_message: BannedWordsManager محمّل (relative)")
    except ImportError:
        _HAS_BWM = False
        BannedWordsManager = None
        BannedScope = None
        _bwm_contains = None
        _bwm_is_greeting = None
        logger.warning(
            "⚠️ BannedWordsManager غير متاح — "
            "سيُستخدم النظام القديم")


# ═════════════════════════════════════════════════════════════════════
# v7.18.45 FIX-DETECTORS-IMPORT
# ═════════════════════════════════════════════════════════════════════

_detectors_module = None
for _path in (
    "handlers.handlers_message_detectors",
    "handlers_message_detectors",
    ".handlers_message_detectors",
):
    try:
        if _path.startswith("."):
            _detectors_module = import_module(
                _path, package=__package__ or None)
        else:
            _detectors_module = import_module(_path)
        break
    except ImportError:
        continue
    except Exception as _e:
        logger.debug("detectors import %s: %s", _path, _e)
        continue

if _detectors_module is None:
    raise ImportError(
        "handlers_message_detectors not found in any expected path")


def _get_det_attr(name: str, default=None, required: bool = False):
    val = getattr(_detectors_module, name, None)
    if val is None:
        if required:
            raise ImportError(f"detectors missing required: {name}")
        return default
    return val


DEBUG_DIAG = _get_det_attr("DEBUG_DIAG", False)
DEBUG_SPAM = _get_det_attr("DEBUG_SPAM", False)
SPAM_SCORE_THRESHOLD = _get_det_attr("SPAM_SCORE_THRESHOLD", 5)
POSTBOT_AUTO_BLOCK_CONFIDENCE = _get_det_attr(
    "POSTBOT_AUTO_BLOCK_CONFIDENCE", 70)
SPAM_HARD_THRESHOLD = _get_det_attr("SPAM_HARD_THRESHOLD", 10)
SPAM_CRITICAL_THRESHOLD = _get_det_attr("SPAM_CRITICAL_THRESHOLD", 15)
ANTIEVASION_COMPACT_WORDS = _get_det_attr(
    "ANTIEVASION_COMPACT_WORDS", False)
_MessageContext = _get_det_attr("_MessageContext", None, required=True)
_strip_combining_marks = _get_det_attr("_strip_combining_marks")
_deleet = _get_det_attr("_deleet")
_apply_homoglyphs_safe = _get_det_attr("_apply_homoglyphs_safe")
_normalize_text = _get_det_attr("_normalize_text", required=True)
_strip_emoji_for_domain = _get_det_attr("_strip_emoji_for_domain")
_has_hidden_chars = _get_det_attr("_has_hidden_chars")
_merge_split_urls = _get_det_attr("_merge_split_urls")
_extract_entity_urls = _get_det_attr("_extract_entity_urls")
_has_link_entity = _get_det_attr("_has_link_entity")
_extract_url_from_button = _get_det_attr("_extract_url_from_button")
_button_is_external = _get_det_attr("_button_is_external")
_extract_button_context = _get_det_attr("_extract_button_context")
_extract_vcard_urls = _get_det_attr("_extract_vcard_urls")
_extract_venue_url = _get_det_attr("_extract_venue_url")
_extract_poll_text = _get_det_attr("_extract_poll_text")
_get_message_button_data = _get_det_attr("_get_message_button_data")
_get_message_button_texts = _get_det_attr("_get_message_button_texts")
_get_message_analysis_text = _get_det_attr("_get_message_analysis_text")
_has_domain_pattern = _get_det_attr("_has_domain_pattern")
_contains_link_enhanced = _get_det_attr("_contains_link_enhanced")
_contains_email = _get_det_attr("_contains_email")
_contains_at_channel = _get_det_attr("_contains_at_channel")
_contains_tg_scheme = _get_det_attr("_contains_tg_scheme")
_has_button_link = _get_det_attr("_has_button_link")
_extract_button_link_urls = _get_det_attr("_extract_button_link_urls")
_extract_spam_words = _get_det_attr("_extract_spam_words")
_count_unique_matches = _get_det_attr("_count_unique_matches")
_count_text_urls = _get_det_attr("_count_text_urls")
_compute_spam_score = _get_det_attr("_compute_spam_score")
_is_postbot_pattern = _get_det_attr("_is_postbot_pattern")
_postbot_pattern_confidence = _get_det_attr("_postbot_pattern_confidence")
# 🆕 v7.9.18 PERF-POSTBOT-MERGE: confidence + match في استدعاء واحد
_postbot_analyze_full = _get_det_attr("_postbot_analyze_full")
analyze_message = _get_det_attr("analyze_message")
get_spam_diagnostics = _get_det_attr("get_spam_diagnostics")
is_spam = _get_det_attr("is_spam")
is_high_confidence_spam = _get_det_attr("is_high_confidence_spam")
is_critical_spam = _get_det_attr("is_critical_spam")
should_ignore_as_low_signal = _get_det_attr("should_ignore_as_low_signal")

logger.info(
    "✅ detectors module loaded from %s",
    _detectors_module.__name__ if hasattr(_detectors_module, "__name__")
    else _detectors_module)


_HAS_MULTILAYER = False
_HAS_ASYNC_DETECTORS = False
analyze_message_full = None
analyze_message_full_async = None
SpamVerdict = None
FINAL_THRESHOLD = 5
LAYER_WEIGHTS: Dict[str, float] = {}

try:
    analyze_message_full = getattr(
        _detectors_module, "analyze_message_full", None)
    analyze_message_full_async = getattr(
        _detectors_module, "analyze_message_full_async", None)
    SpamVerdict = getattr(_detectors_module, "SpamVerdict", None)
    FINAL_THRESHOLD = getattr(_detectors_module, "FINAL_THRESHOLD", 5)
    LAYER_WEIGHTS = getattr(_detectors_module, "LAYER_WEIGHTS", {}) or {}

    TEXT_LAYER_ENABLED = getattr(
        _detectors_module, "TEXT_LAYER_ENABLED", False)
    OCR_LAYER_ENABLED = getattr(
        _detectors_module, "OCR_LAYER_ENABLED", False)
    AUDIO_LAYER_ENABLED = getattr(
        _detectors_module, "AUDIO_LAYER_ENABLED", False)
    URL_LAYER_ENABLED = getattr(
        _detectors_module, "URL_LAYER_ENABLED", False)
    METADATA_LAYER_ENABLED = getattr(
        _detectors_module, "METADATA_LAYER_ENABLED", False)
    OBFUSCATION_LAYER_ENABLED = getattr(
        _detectors_module, "OBFUSCATION_LAYER_ENABLED", False)
    BEHAVIORAL_LAYER_ENABLED = getattr(
        _detectors_module, "BEHAVIORAL_LAYER_ENABLED", False)

    _HAS_MULTILAYER = analyze_message_full is not None
    _HAS_ASYNC_DETECTORS = analyze_message_full_async is not None
except Exception as _e:
    logger.warning("multilayer extraction failed: %s", _e)
    TEXT_LAYER_ENABLED = False
    OCR_LAYER_ENABLED = False
    AUDIO_LAYER_ENABLED = False
    URL_LAYER_ENABLED = False
    METADATA_LAYER_ENABLED = False
    OBFUSCATION_LAYER_ENABLED = False
    BEHAVIORAL_LAYER_ENABLED = False


_HAS_DET_RUN_IN_POOL = False
_HAS_DET_SHUTDOWN_EXECUTOR = False
_det_run_in_pool: Optional[Callable[..., Awaitable[Any]]] = None
_det_shutdown_default_executor: Optional[Callable[..., Awaitable[Any]]] = None

try:
    _det_run_in_pool = getattr(_detectors_module, "_run_in_pool", None)
    _HAS_DET_RUN_IN_POOL = callable(_det_run_in_pool)
except Exception:
    _HAS_DET_RUN_IN_POOL = False

try:
    _det_shutdown_default_executor = getattr(
        _detectors_module, "shutdown_default_executor", None)
    _HAS_DET_SHUTDOWN_EXECUTOR = callable(_det_shutdown_default_executor)
except Exception:
    _HAS_DET_SHUTDOWN_EXECUTOR = False

if not _HAS_DET_RUN_IN_POOL:
    logger.debug(
        "detectors: _run_in_pool غير متاح "
        "(detectors أقدم من v4.0.7) — سيُستخدم asyncio.to_thread")
if not _HAS_DET_SHUTDOWN_EXECUTOR:
    logger.debug(
        "detectors: shutdown_default_executor غير متاح "
        "(detectors أقدم من v4.0.8)")


try:
    from database_auto_block import (
        ensure_table as _ensure_autoblock_table,
        is_blocked as _is_source_blocked,
        add_source as _add_blocked_source,
        list_blocked as _list_blocked_sources,
        remove_source as _remove_blocked_source,
    )
    _HAS_AUTO_BLOCK = True
except ImportError as _e_ab:
    _HAS_AUTO_BLOCK = False
    logger.debug("database_auto_block import failed: %s", _e_ab)

    async def _ensure_autoblock_table() -> bool:
        return False

    async def _is_source_blocked(source_id) -> bool:
        return False

    async def _add_blocked_source(*args, **kwargs) -> bool:
        return False

    async def _list_blocked_sources(limit: int = 100):
        return []

    async def _remove_blocked_source(source_id: int) -> bool:
        return False


try:
    from replies import analyze_sentiment  # noqa: F401
except ImportError:
    analyze_sentiment = None


try:
    from telegram import (
        MessageOriginUser, MessageOriginHiddenUser,
        MessageOriginChat, MessageOriginChannel,
    )
    _HAS_MESSAGE_ORIGIN = True
except ImportError:
    MessageOriginUser = MessageOriginHiddenUser = None
    MessageOriginChat = MessageOriginChannel = None
    _HAS_MESSAGE_ORIGIN = False


# ═════════════════════════════════════════════════════════════════════
# v7.18.39 FIX-WARMUP-1 + v7.18.44 FIX-WARMUP-IMPORT
# v7.18.61 FIX-BWM-PREWARM: + pre-compile banned patterns (no-op الآن)
# v7.18.62 FIX-BWM-SUBSTRING: prewarm لم يعد ضرورياً (substring match)
# ═════════════════════════════════════════════════════════════════════

async def warmup_detectors_pool() -> bool:
    """v7.18.39 FIX-WARMUP-1: تسخين مجمع detectors + الوحدات الثقيلة.
    v7.18.61: يُنادي warmup_banned_words_patterns.
    v7.18.62: warmup_banned_words_patterns أصبحت no-op (substring)."""
    import importlib as _importlib
    ok = True

    if _detectors_module is not None:
        try:
            get_pool = getattr(_detectors_module, "_get_shared_pool", None)
            if callable(get_pool):
                _ = get_pool()
                logger.info("✅ detectors pool warmed")
        except Exception as e:
            logger.debug("warmup: _get_shared_pool: %s", e)
            ok = False

    for _mod_name in ("PIL", "PIL.Image", "numpy",
                      "cv2", "pytesseract", "aiohttp"):
        try:
            _importlib.import_module(_mod_name)
        except ImportError:
            continue
        except Exception as e:
            logger.debug("warmup: import %s: %s", _mod_name, e)

    try:
        if _detectors_module is not None:
            _warm_norm = getattr(
                _detectors_module, "_normalize_text", None)
            if callable(_warm_norm):
                _ = _warm_norm("warmup")
    except Exception as _e:
        logger.debug("warmup: _normalize_text: %s", _e)

    # v7.18.61/62: prewarm banned patterns (no-op في v7.18.62)
    try:
        _warm_patterns = globals().get("warmup_banned_words_patterns")
        if callable(_warm_patterns):
            await _warm_patterns()
    except Exception as _wp:
        logger.debug("warmup patterns: %s", _wp)

    logger.info(
        "🔥 warmup_detectors_pool: done | ok=%s | "
        "has_async=%s | has_sync=%s | timeout=%.1fs",
        ok, _HAS_ASYNC_DETECTORS, _HAS_MULTILAYER, _SPAM_ASYNC_TIMEOUT)
    return ok


# v7.18.62 FIX-BWM-SUBSTRING: prewarm لم يعد ضرورياً (no-op)
async def warmup_banned_words_patterns() -> int:
    """
    v7.18.62 FIX-BWM-SUBSTRING: لم تعد ضرورية.

    بعد الانتقال إلى substring matching (لا regex)، لا وجود لـ
    patterns تحتاج warmup. هذه الدالة محفوظة كـ no-op لـ backward
    compatibility مع bot.py الذي يستدعيها.

    تعيد 0 دائماً (لا يوجد شيء لتسخينه).
    """
    logger.debug(
        "BWM-PATTERNS-WARMUP: skipped "
        "(v7.18.62 uses substring, no patterns needed)")
    return 0


def _env_flag(name: str, default: bool = True) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


_TRUE_STRINGS = frozenset({
    "1", "true", "yes", "on", "enabled", "enable", "y",
    "نعم", "مفعل", "مفعّل",
})
_FALSE_STRINGS = frozenset({
    "0", "false", "no", "off", "disabled", "disable", "n",
    "لا", "غير مفعل", "غير مفعّل",
})


def _as_bool(value, default=False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        v = value.strip().lower()
        if v in _TRUE_STRINGS:
            return True
        if v in _FALSE_STRINGS:
            return False
    return default


async def _maybe_await(value):
    """إذا كانت value coroutine، انتظرها. وإلا أعِدها كما هي."""
    if asyncio.iscoroutine(value):
        return await value
    return value


# ═════════════════════════════════════════════════════════════════════
# v7.18.42 FIX-DEV-IDS + v7.18.43 FIX-DEV-IDS-STR + v7.18.45 FIX-DEV-IDS-INT
# ═════════════════════════════════════════════════════════════════════
def _is_dev_user(user_id) -> bool:
    """فحص موحّد لصلاحيات المطور (developer/owner)."""
    try:
        if not user_id:
            return False
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            return False

        for attr_name in ('DEVELOPER_IDS', 'DEV_IDS', 'OWNER_IDS'):
            try:
                ids_attr = getattr(CONFIG, attr_name, None)
                if ids_attr is None:
                    continue
                if isinstance(ids_attr, (int, float)):
                    ids_attr = [int(ids_attr)]
                elif isinstance(ids_attr, str):
                    ids_attr = [
                        x.strip()
                        for x in ids_attr.split(',')
                        if x.strip()
                    ]
                try:
                    for dev_id in ids_attr:
                        try:
                            if int(dev_id) == uid:
                                return True
                        except (TypeError, ValueError):
                            continue
                except TypeError:
                    continue
            except Exception:
                continue

        for attr in ('is_developer', 'is_dev', 'is_owner'):
            fn = getattr(CONFIG, attr, None)
            if callable(fn):
                try:
                    if fn(uid):
                        return True
                except Exception:
                    continue

        primary = int(getattr(CONFIG, 'PRIMARY_OWNER_ID', 0) or 0)
        return bool(primary and uid == primary)
    except Exception:
        return False


def _row_to_dict_local(row) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    if isinstance(row, dict):
        return row
    try:
        if hasattr(row, 'keys'):
            return {k: row[k] for k in row.keys()}
    except Exception:
        pass
    try:
        return dict(row)
    except (TypeError, ValueError):
        return None


# ═════════════════════════════════════════════════════════════════════
# v7.18.45 FIX-RUN-SYNC-KWARGS + v7.18.46 FIX-RUN-SYNC-SAFE-FALLBACK
# ═════════════════════════════════════════════════════════════════════
async def _run_sync_in_pool(
    fn: Callable[..., Any],
    *args: Any,
    timeout: float = 30.0,
    **kwargs: Any,
) -> Any:
    if kwargs:
        fn = functools.partial(fn, **kwargs)

    if _HAS_DET_RUN_IN_POOL and _det_run_in_pool is not None:
        try:
            return await _det_run_in_pool(fn, *args, timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning(
                "_run_sync_in_pool: timeout after %.1fs — fn=%s",
                timeout, getattr(fn, "__name__", repr(fn)))
            raise
        except (RuntimeError, OSError) as _e:
            logger.debug(
                "_run_in_pool scheduling failed (%s: %s) — "
                "falling back to asyncio.to_thread",
                type(_e).__name__, _e)
        except Exception as _e:
            logger.debug(
                "_run_in_pool raised during execution (%s: %s) — "
                "re-raising to avoid double execution",
                type(_e).__name__, _e)
            raise

    if timeout and timeout > 0:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(fn, *args), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning(
                "_run_sync_in_pool (fallback): timeout after %.1fs — fn=%s",
                timeout, getattr(fn, "__name__", repr(fn)))
            raise
    return await asyncio.to_thread(fn, *args)


def _run_sync_in_pool_available() -> bool:
    return _HAS_DET_RUN_IN_POOL


_ANTIFLOOD_ENABLED = _env_flag("ANTIFLOOD_ENABLED", True)
_SLOW_MODE_AUTO = _env_flag("SLOW_MODE_AUTO", True)
_SLOW_MODE_UNSUPPORTED = False
_SLOW_MODE_LAST_WARN_TS = 0.0

_MULTILAYER_ENABLED = (
    _env_flag("MULTILAYER_ENABLED", True)
    and (_HAS_MULTILAYER or _HAS_ASYNC_DETECTORS)
)

_FORCE_DELETE_BUTTON_LINKS = _env_flag("FORCE_DELETE_BUTTON_LINKS", True)
_FORCE_DELETE_POSTBOT_FORWARDS = _env_flag(
    "FORCE_DELETE_POSTBOT_FORWARDS", True)

_BAN_ADD_RATE_LIMIT = _env_flag("BAN_ADD_RATE_LIMIT", True)
_BAN_ADD_RATE_MAX = 10
_BAN_ADD_RATE_WINDOW = 60.0
_BOT_DATA_SLOW_MODE_PRUNE_THRESHOLD = 10000
_BOT_DATA_SLOW_MODE_PRUNE_COOLDOWN = 300.0

_POSTBOT_CHANNEL_NAMES = frozenset({
    "news", "news post bot", "news (post bot)",
    "post bot", "postbot", "post-bot", "post_bot",
    "news postbot", "news post-bot", "news post_bot",
    "post bot news", "postbotnews", "postbot news",
    "post news", "news bot", "newsbot",
    "بوت النشر", "بوت نشر", "بوست بوت", "بوستبوت",
    "نشر بوت", "أخبار بوت", "بوت الأخبار",
    "قناة النشر", "قناة نشر",
})

_POSTBOT_RAW_IDS: frozenset = frozenset({3826578265})

_POSTBOT_CHANNEL_IDS: frozenset = frozenset({
    3826578265, -3826578265, -1003826578265,
})

_POSTBOT_NAME_REGEX = re.compile(
    r"(?i)(?:"
    r"post[\s\-_]*bot"
    r"|news[\s\-_]*post"
    r"|post[\s\-_]*news"
    r"|newsbot"
    r"|بوست[\s\-_]*بوت"
    r"|بوت[\s\-_]*(?:نشر|بوست|أخبار)"
    r"|نشر[\s\-_]*بوت"
    r"|أخبار[\s\-_]*بوت"
    r")"
)

_POSTBOT_WORD_POST_RE = re.compile(r'(?i)\bpost\b')
_POSTBOT_WORD_BOT_RE = re.compile(r'(?i)\bbot\b')


def _normalize_tg_id(cid) -> Optional[int]:
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return None
    cid = abs(cid)
    if cid >= 10**12:
        cid = cid - 10**12
    return cid


def _is_postbot_channel_name(name: str) -> bool:
    if not name:
        return False
    try:
        name_lower = str(name).lower().strip()
        for candidate in _POSTBOT_CHANNEL_NAMES:
            if candidate in name_lower:
                return True
        if _POSTBOT_NAME_REGEX.search(name_lower):
            return True
        has_post = bool(_POSTBOT_WORD_POST_RE.search(name_lower))
        has_bot = bool(_POSTBOT_WORD_BOT_RE.search(name_lower))
        if has_post and has_bot:
            return True
        if "news" in name_lower and (
            _POSTBOT_WORD_POST_RE.search(name_lower)
            or _POSTBOT_WORD_BOT_RE.search(name_lower)
        ):
            return True
    except Exception:
        pass
    return False


LOG_RATE_LIMIT_PER_MIN = 30
LOG_RATE_WINDOW_SEC = 60.0
LOG_RETRY_ATTEMPTS = 3
LOG_RETRY_BASE_DELAY = 0.5

DEV_LOG_CACHE_TTL = 300.0
CACHE_CLEANUP_INTERVAL = 3600
MAX_GROUP_LIMITERS_CACHE = 1000
MAX_COMPILED_BANNED_PATTERNS = 5000

TRANSLATION_REPLY_DELETE_DELAY = 30
TRANSLATION_MIN_TEXT_LENGTH = 2
TRANSLATION_MAX_TEXT_LENGTH = 500
PENALTY_MESSAGE_DELETE_DELAY = 10

_FORWARD_NOTIFY_COOLDOWN_SECONDS = 300.0
_FORWARD_NOTIFY_MAX_KEYS = 5000
_GROUP_LOG_PREVIEW_LENGTH = 150
_COLUMNS_RETRY_COOLDOWN_SEC = 300.0
_COLUMNS_LOG_THROTTLE_SEC = 1800.0
_DELETE_FAILURE_NOTIFY_THRESHOLD = 3
_DELETE_FAILURE_NOTIFY_WINDOW = 60.0

_FLOOD_TRACKER_MAX_KEYS = 5000
_FLOOD_TRACKER_STALE_SEC = 300.0
_FLOOD_MAX_MESSAGES_LIMIT = 100
_FLOOD_MAX_WINDOW_SEC = 3600
_FLOOD_MIN_WINDOW_SEC = 1
_FLOOD_MIN_DURATION_SEC = 60
_FLOOD_DEFAULT_MESSAGES = 5
_FLOOD_DEFAULT_WINDOW = 10
_FLOOD_DEFAULT_PENALTY = "mute"
_FLOOD_DEFAULT_DURATION = 3600

_FLOOD_DEQUE_BUFFER = 5
_FLOOD_DEQUE_MAXLEN = _FLOOD_MAX_MESSAGES_LIMIT + _FLOOD_DEQUE_BUFFER

_FLOOD_COOLDOWN_SEC = 10.0
_FLOOD_COOLDOWN_MAX_KEYS = 5000

_BAN_WORD_MIN_LEN = 2
_BAN_WORD_MAX_LEN = 100

_PRIVATE_SIG_CACHE_MAX = 128

_IDLE_TX_NOTIFY_COOLDOWN = 3600.0
_idle_tx_last_notify: Dict[int, float] = {}
_idle_tx_notify_lock = asyncio.Lock()

FEATURE_LOG_DELETIONS = _env_flag("LOG_DELETIONS", True)
FEATURE_LOG_PENALTIES = _env_flag("LOG_PENALTIES", True)
FEATURE_LOG_GIFTS = _env_flag("LOG_GIFTS", True)
FEATURE_LOG_ADMIN_CHANGES = _env_flag("LOG_ADMIN_CHANGES", True)

_DEBUG_DIAG = DEBUG_DIAG
_DEBUG_SPAM = DEBUG_SPAM

_TRANSLATION_CACHE: Dict[Tuple[str, str], Tuple[str, float]] = {}
_TRANSLATION_CACHE_TTL = 300.0
_TRANSLATION_CACHE_MAX = 500
_TRANSLATION_TIMEOUT_SEC = 8.0

_GROUP_LOG_CHANNEL_CACHE_TTL = 60.0
_GROUP_LOG_CHANNEL_CACHE_MAX = 2000
_GROUP_LOG_CHANNEL_CACHE_MAX_STALE = 600.0
_group_log_channel_cache: Dict[int, Tuple[Any, float]] = {}


def _invalidate_group_log_cache(chat_id: Optional[int] = None) -> None:
    try:
        if chat_id is None:
            _group_log_channel_cache.clear()
        else:
            _group_log_channel_cache.pop(int(chat_id), None)
    except Exception:
        pass


async def _get_group_log_channel_cached(chat_id: int):
    now = time.monotonic()
    try:
        entry = _group_log_channel_cache.get(int(chat_id))
    except (TypeError, ValueError):
        entry = None
    if entry is not None:
        cached_value, cached_at = entry
        if now - cached_at < _GROUP_LOG_CHANNEL_CACHE_TTL:
            return cached_value
    getter = getattr(DB, 'get_group_log_channel', None)
    if not callable(getter):
        return None
    try:
        value = await getter(chat_id)
    except Exception as e:
        logger.debug(
            "_get_group_log_channel_cached(%s): %s", chat_id, e)
        if entry is not None:
            cached_value, cached_at = entry
            if now - cached_at < _GROUP_LOG_CHANNEL_CACHE_MAX_STALE:
                return cached_value
        return None
    if len(_group_log_channel_cache) >= _GROUP_LOG_CHANNEL_CACHE_MAX:
        try:
            oldest = sorted(
                _group_log_channel_cache.items(),
                key=lambda kv: kv[1][1],
            )[: max(1, _GROUP_LOG_CHANNEL_CACHE_MAX // 5)]
            for k, _ in oldest:
                _group_log_channel_cache.pop(k, None)
        except Exception:
            pass
    _group_log_channel_cache[int(chat_id)] = (value, now)
    return value


_SEC_SETTINGS_LOCAL_TTL = 15.0
_SEC_SETTINGS_LOCAL_MAX = 3000
_sec_settings_local_cache: Dict[int, Tuple[Dict[str, Any], float]] = {}

_ARS_LOCAL_TTL = 5.0
_ARS_LOCAL_MAX = 3000
_ars_local_cache: Dict[int, Tuple[Dict[str, Any], float]] = {}


def _invalidate_sec_settings_local(chat_id: Optional[int] = None) -> None:
    try:
        if chat_id is None:
            _sec_settings_local_cache.clear()
        else:
            _sec_settings_local_cache.pop(int(chat_id), None)
    except Exception:
        pass


def _invalidate_ars_local_cache(chat_id: Optional[int] = None) -> None:
    try:
        if chat_id is None:
            _ars_local_cache.clear()
        else:
            _ars_local_cache.pop(int(chat_id), None)
    except Exception:
        pass


_PENALTY_DURATION_OVERRIDE_CACHE: Dict[str, Tuple[Optional[int], float]] = {}
_PENALTY_DURATION_OVERRIDE_TTL = 60.0
_PENALTY_DURATION_OVERRIDE_MAX = 64


def _invalidate_penalty_duration_override_cache(
    penalty_type: Optional[str] = None,
) -> None:
    try:
        if penalty_type is None:
            _PENALTY_DURATION_OVERRIDE_CACHE.clear()
        else:
            _PENALTY_DURATION_OVERRIDE_CACHE.pop(penalty_type, None)
    except Exception:
        pass


async def _get_penalty_duration_override(
    penalty_type: str,
) -> Optional[int]:
    if not penalty_type:
        return None
    now = time.monotonic()
    entry = _PENALTY_DURATION_OVERRIDE_CACHE.get(penalty_type)
    if entry is not None:
        cached_value, cached_at = entry
        if now - cached_at < _PENALTY_DURATION_OVERRIDE_TTL:
            return cached_value

    value: Optional[int] = None
    try:
        getter = getattr(DB, "get_setting", None)
        if callable(getter):
            raw = getter(f"penalty_duration_{penalty_type}")
            if asyncio.iscoroutine(raw):
                raw = await raw
            if raw is not None and str(raw).strip():
                try:
                    parsed = int(str(raw).strip())
                    if parsed >= 0:
                        value = parsed
                except (ValueError, TypeError):
                    value = None
    except Exception as e:
        logger.debug(
            "_get_penalty_duration_override(%s): %s",
            penalty_type, e)

    if len(_PENALTY_DURATION_OVERRIDE_CACHE) >= _PENALTY_DURATION_OVERRIDE_MAX:
        try:
            oldest = sorted(
                _PENALTY_DURATION_OVERRIDE_CACHE.items(),
                key=lambda kv: kv[1][1],
            )[: max(1, _PENALTY_DURATION_OVERRIDE_MAX // 4)]
            for k, _ in oldest:
                _PENALTY_DURATION_OVERRIDE_CACHE.pop(k, None)
        except Exception:
            pass
    _PENALTY_DURATION_OVERRIDE_CACHE[penalty_type] = (value, now)
    return value


_ADMIN_CHECK_CACHE_TTL = 30.0
_ADMIN_CHECK_CACHE_MAX = 3000
_admin_check_cache: Dict[Tuple[int, int], Tuple[bool, float]] = {}


def _invalidate_admin_check_cache(
    chat_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> None:
    try:
        if chat_id is None:
            _admin_check_cache.clear()
            return
        if user_id is None:
            to_del = [
                k for k in _admin_check_cache
                if k[0] == int(chat_id)
            ]
            for k in to_del:
                _admin_check_cache.pop(k, None)
        else:
            _admin_check_cache.pop((int(chat_id), int(user_id)), None)
    except Exception:
        pass


_private_handler_signature_cache: Dict[str, bool] = {}
_private_sig_cache_lock = threading.Lock()


_flood_tracker: DefaultDict[Tuple[int, int], deque] = defaultdict(
    lambda: deque(maxlen=_FLOOD_DEQUE_MAXLEN))
_flood_lock = asyncio.Lock()
_flood_last_cleanup = 0.0

_flood_cooldown_until: Dict[Tuple[int, int], float] = {}

_ban_add_tracker: DefaultDict[int, deque] = defaultdict(
    lambda: deque(maxlen=_BAN_ADD_RATE_MAX + 5))
_ban_add_lock = asyncio.Lock()
_ban_add_last_cleanup = 0.0


_prune_caches_lock = asyncio.Lock()


async def _check_flood(
    chat_id: int, user_id: int, max_messages: int, window_sec: float,
) -> bool:
    try:
        max_messages = max(1, min(int(max_messages), _FLOOD_MAX_MESSAGES_LIMIT))
    except (TypeError, ValueError):
        max_messages = _FLOOD_DEFAULT_MESSAGES
    try:
        window_sec = max(
            float(_FLOOD_MIN_WINDOW_SEC),
            min(float(window_sec), float(_FLOOD_MAX_WINDOW_SEC)))
    except (TypeError, ValueError):
        window_sec = float(_FLOOD_DEFAULT_WINDOW)
    now = time.monotonic()
    key = (chat_id, user_id)
    async with _flood_lock:
        cooldown_until = _flood_cooldown_until.get(key, 0.0)
        if now < cooldown_until:
            return True
        tracker = _flood_tracker[key]
        while tracker and now - tracker[0] > window_sec:
            tracker.popleft()
        tracker.append(now)
        exceeded = len(tracker) > max_messages
        if exceeded:
            _flood_cooldown_until[key] = now + _FLOOD_COOLDOWN_SEC
            return True
        return False


async def _check_ban_add_rate(user_id: int) -> bool:
    if not _BAN_ADD_RATE_LIMIT:
        return False
    now = time.monotonic()
    async with _ban_add_lock:
        tracker = _ban_add_tracker[user_id]
        while tracker and now - tracker[0] > _BAN_ADD_RATE_WINDOW:
            tracker.popleft()
        if len(tracker) >= _BAN_ADD_RATE_MAX:
            return True
        tracker.append(now)
        return False


async def _cleanup_flood_tracker(force: bool = False) -> int:
    global _flood_last_cleanup, _ban_add_last_cleanup
    now = time.monotonic()
    if not force and now - _flood_last_cleanup < 60.0:
        return 0
    removed = 0
    overflow_snapshot: List[Tuple[Tuple[int, int], deque]] = []
    async with _flood_lock:
        _flood_last_cleanup = now
        stale_keys = [
            k for k, dq in _flood_tracker.items()
            if not dq or now - dq[-1] > _FLOOD_TRACKER_STALE_SEC
        ]
        for k in stale_keys:
            _flood_tracker.pop(k, None)
            removed += 1
        stale_cd = [
            k for k, until in _flood_cooldown_until.items()
            if until < now
        ]
        for k in stale_cd:
            _flood_cooldown_until.pop(k, None)
            removed += 1
        if len(_flood_cooldown_until) > _FLOOD_COOLDOWN_MAX_KEYS:
            oldest_cd = sorted(
                _flood_cooldown_until.items(),
                key=lambda kv: kv[1])[: max(
                    1, len(_flood_cooldown_until) // 4)]
            for k, _ in oldest_cd:
                _flood_cooldown_until.pop(k, None)
                removed += 1
        if len(_flood_tracker) > _FLOOD_TRACKER_MAX_KEYS:
            overflow_snapshot = list(_flood_tracker.items())
    if overflow_snapshot:
        oldest = sorted(
            overflow_snapshot,
            key=lambda kv: kv[1][-1] if kv[1] else 0.0)
        async with _flood_lock:
            current_size = len(_flood_tracker)
            if current_size > _FLOOD_TRACKER_MAX_KEYS:
                target_size = _FLOOD_TRACKER_MAX_KEYS * 3 // 4
                to_del = current_size - target_size
                for k, _ in oldest[:max(1, to_del)]:
                    if k in _flood_tracker:
                        _flood_tracker.pop(k, None)
                        removed += 1
    try:
        if now - _ban_add_last_cleanup > 60.0:
            async with _ban_add_lock:
                _ban_add_last_cleanup = now
                stale_ban = [
                    uid for uid, dq in _ban_add_tracker.items()
                    if not dq or now - dq[-1] > _BAN_ADD_RATE_WINDOW * 2
                ]
                for uid in stale_ban:
                    _ban_add_tracker.pop(uid, None)
                    removed += 1
    except Exception:
        pass
    return removed


def _flood_tracker_stats() -> Dict[str, int]:
    try:
        return {
            "keys": len(_flood_tracker),
            "max_keys": _FLOOD_TRACKER_MAX_KEYS,
            "stale_sec": int(_FLOOD_TRACKER_STALE_SEC),
            "ban_add_keys": len(_ban_add_tracker),
            "cooldown_keys": len(_flood_cooldown_until),
        }
    except Exception:
        return {}


_shutdown_started: bool = False


def _mark_shutdown_started():
    global _shutdown_started
    _shutdown_started = True


def _is_shutting_down() -> bool:
    return _shutdown_started


def _reset_shutdown_for_tests():
    global _shutdown_started, _SLOW_MODE_UNSUPPORTED
    _shutdown_started = False
    _SLOW_MODE_UNSUPPORTED = False
    try:
        with _private_sig_cache_lock:
            _private_handler_signature_cache.clear()
    except Exception:
        pass


_columns_initialized = False
_columns_init_lock = asyncio.Lock()
_columns_last_attempt_ts = 0.0
_columns_last_error_log_ts = 0.0
_columns_bg_task: Optional[asyncio.Task] = None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


async def _notify_dev_about_idle_tx(
    bot, reason: str = "", *, force: bool = False,
) -> Optional[Dict[str, Any]]:
    try:
        audit_fn = getattr(DB, 'audit_idle_in_transactions', None)
        if not callable(audit_fn):
            logger.debug(
                "_notify_dev_about_idle_tx: "
                "DB.audit_idle_in_transactions غير متاح "
                "(يتطلب database.py v7.7.62+)")
            return None
        try:
            report = await audit_fn()
        except Exception as e:
            logger.warning(
                "_notify_dev_about_idle_tx: audit query failed: %s", e)
            return None
        if not isinstance(report, dict):
            return None
        count = int(report.get('count') or 0)
        if count == 0:
            logger.debug(
                "_notify_dev_about_idle_tx: نظيف (reason=%s)", reason)
            return report
        if bot is None:
            logger.warning(
                "_notify_dev_about_idle_tx: bot=None — "
                "لا يمكن إرسال الإشعار (count=%d)", count)
            return report
        owner_id = int(getattr(CONFIG, 'PRIMARY_OWNER_ID', 0) or 0)
        if not owner_id:
            logger.warning(
                "_notify_dev_about_idle_tx: PRIMARY_OWNER_ID غير محدّد")
            return report
        if not force:
            now = time.monotonic()
            last = _idle_tx_last_notify.get(0, 0.0)
            if now - last < _IDLE_TX_NOTIFY_COOLDOWN:
                logger.debug(
                    "_notify_dev_about_idle_tx: cooldown نشط "
                    "(count=%d، سيُبلغ لاحقاً)", count)
                return report
            async with _idle_tx_notify_lock:
                now = time.monotonic()
                last = _idle_tx_last_notify.get(0, 0.0)
                if now - last < _IDLE_TX_NOTIFY_COOLDOWN:
                    return report
                _idle_tx_last_notify[0] = now

        app_matches = int(report.get('app_matches') or 0)
        total = int(report.get('total_idle_tx') or 0)
        lines = [
            "🔴 <b>idle-in-transaction detected</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"📊 العدد: <b>{count}</b>",
        ]
        if app_matches:
            lines.append(
                f"🚨 من <code>relax_bot</code>: <b>{app_matches}</b>")
        if total != count:
            lines.append(
                f"📈 إجمالي كل التطبيقات: <b>{total}</b>")
        if reason:
            lines.append(f"📌 السبب: <code>{escape(reason)}</code>")
        lines.append("")
        items = report.get('items') or []
        for item in items[:5]:
            try:
                pid = item.get('pid')
                app = item.get('app') or '?'
                idle = item.get('idle_sec', 0)
                tx_age = item.get('tx_age_sec', 0)
                xmin = item.get('backend_xmin') or '—'
                q = (item.get('query') or '')[:120]
                lines.append(
                    f"🔴 pid=<code>{pid}</code> "
                    f"[<code>{escape(str(app))}</code>]")
                lines.append(
                    f"   idle=<b>{idle}s</b> "
                    f"tx_age=<b>{tx_age}s</b> "
                    f"xmin=<code>{escape(str(xmin))}</code>")
                if q:
                    lines.append(f"   <i>{escape(q)}</i>")
                lines.append("")
            except Exception:
                continue
        if count > 5:
            lines.append(f"<i>… و{count - 5} اتصال آخر</i>")
            lines.append("")
        lines.append("━━━━━━━━━━━━━━━━━━━━")
        lines.append("💡 راجع database.py v7.7.61 (TX-1..4)")
        lines.append(
            "🔧 استخدم <code>/db_idle</code> للتفاصيل الكاملة.")
        text = "\n".join(lines)
        if len(text) > 4000:
            text = text[:4000] + "\n…"
        try:
            await safe_send(bot, owner_id, text, parse_mode='HTML')
            logger.warning(
                "🔔 idle-tx notification sent (count=%d، ours=%d، reason=%s)",
                count, app_matches, reason or "n/a")
        except Exception as e:
            logger.warning(
                "_notify_dev_about_idle_tx: safe_send failed: %s", e)
        return report
    except Exception as e:
        logger.warning(
            "_notify_dev_about_idle_tx: unexpected: %s", e, exc_info=True)
        return None


async def _do_lazy_init_columns_migration(bot=None) -> None:
    """v7.18.48 FIX-LAG-3: التنفيذ الفعلي لـ migration في background."""
    global _columns_initialized, _columns_last_error_log_ts

    db_type = _db_type()
    logger.info("🔧 v7.18.48 FIX-LAG-3: Auto-migration (DB_TYPE=%s)", db_type)

    cols = [
        ("delete_protected_any", "INTEGER DEFAULT 0",
         "TINYINT(1) DEFAULT 0"),
        ("delete_postbot_pattern", "INTEGER DEFAULT 0",
         "TINYINT(1) DEFAULT 0"),
        ("delete_spam_score", "INTEGER DEFAULT 1",
         "TINYINT(1) DEFAULT 1"),
        ("delete_at_channel", "INTEGER DEFAULT 0",
         "TINYINT(1) DEFAULT 0"),
        ("delete_tg_scheme", "INTEGER DEFAULT 1",
         "TINYINT(1) DEFAULT 1"),
        ("delete_button_links", "INTEGER DEFAULT 1",
         "TINYINT(1) DEFAULT 1"),
        ("delete_emails", "INTEGER DEFAULT 0",
         "TINYINT(1) DEFAULT 0"),
        ("delete_polls", "INTEGER DEFAULT 0",
         "TINYINT(1) DEFAULT 0"),
        ("delete_protected_forward", "INTEGER DEFAULT 0",
         "TINYINT(1) DEFAULT 0"),
    ]

    migration_ok = True
    unexpected_failures: List[str] = []

    if db_type == "postgres":
        try:
            additions = ", ".join(
                f"ADD COLUMN IF NOT EXISTS {col} {sqlite_def}"
                for col, sqlite_def, _ in cols)
            await DB.execute(
                f"ALTER TABLE group_security {additions}")
            logger.info(
                "✅ PERF-9: عمود %d أُضيفوا في ALTER واحد (PG)",
                len(cols))
        except Exception as bulk_e:
            logger.warning(
                "⚠️ PG bulk ALTER فشل — fallback فردي: %s", bulk_e)
            for col_name, sqlite_def, _ in cols:
                try:
                    await DB.execute(
                        "ALTER TABLE group_security "
                        f"ADD COLUMN IF NOT EXISTS "
                        f"{col_name} {sqlite_def}")
                except Exception as col_e:
                    m = str(col_e).lower()
                    if ("already exists" not in m
                            and "duplicate" not in m):
                        migration_ok = False
                        unexpected_failures.append(
                            f"{col_name}: {col_e}")
    else:
        for col_name, sqlite_def, mysql_def in cols:
            try:
                if db_type == "mysql":
                    try:
                        await DB.execute(
                            "ALTER TABLE group_security "
                            f"ADD COLUMN {col_name} {mysql_def}")
                    except Exception as e:
                        m = str(e).lower()
                        if ("duplicate" not in m
                                and "already exists" not in m):
                            migration_ok = False
                            unexpected_failures.append(
                                f"{col_name}: {e}")
                else:
                    try:
                        await DB.execute(
                            "ALTER TABLE group_security "
                            f"ADD COLUMN {col_name} {sqlite_def}")
                    except Exception as e:
                        m = str(e).lower()
                        if "database is locked" in m or \
                           "database table is locked" in m:
                            logger.warning(
                                "⚠️ SQLite lock أثناء ALTER %s "
                                "— سيُعاد في الدورة التالية",
                                col_name)
                            migration_ok = False
                            unexpected_failures.append(
                                f"{col_name}: locked")
                        elif ("duplicate" not in m
                                and "already exists" not in m):
                            migration_ok = False
                            unexpected_failures.append(
                                f"{col_name}: {e}")
            except Exception as e:
                migration_ok = False
                unexpected_failures.append(f"{col_name}: {e}")

    if _HAS_AUTO_BLOCK:
        try:
            await _ensure_autoblock_table()
        except Exception as e:
            logger.debug("auto_block table init: %s", e)

    try:
        await internal_cache.clear()
        logger.info("✅ internal_cache cleared")
    except Exception:
        pass

    _invalidate_group_log_cache()
    _invalidate_sec_settings_local()
    _invalidate_ars_local_cache()
    _invalidate_admin_check_cache()
    _invalidate_penalty_duration_override_cache()

    if migration_ok:
        _columns_initialized = True
        logger.info(
            "✅ v7.18.48 FIX-LAG-3: migration اكتمل بنجاح (background)")
    elif unexpected_failures:
        now = time.monotonic()
        if now - _columns_last_error_log_ts >= _COLUMNS_LOG_THROTTLE_SEC:
            _columns_last_error_log_ts = now
            logger.error(
                "❌ migration_ok=False — فشل %d عمود: %s",
                len(unexpected_failures),
                "; ".join(unexpected_failures[:5]))
            logger.error(
                "⚠️ المخطط غير متزامن — قد تفشل عمليات القراءة/الكتابة "
                "على group_security. راجع سجلات DB.")
        else:
            logger.debug(
                "migration failed (%d cols) — log throttled",
                len(unexpected_failures))
        if bot is not None:
            try:
                _spawn_tracked_task(
                    _notify_dev_about_idle_tx(
                        bot,
                        reason=(
                            f"migration_failed:"
                            f"{len(unexpected_failures)}_cols")),
                    label="idle-tx-notify-migration")
            except Exception as _e_it:
                logger.debug(
                    "idle-tx spawn after migration fail: %s", _e_it)


async def _lazy_init_columns(bot=None):
    """v7.18.48 FIX-LAG-3: fire-and-forget."""
    global _columns_initialized, _columns_last_attempt_ts
    global _columns_bg_task

    if _columns_initialized:
        return

    now = time.monotonic()
    if (
        _columns_last_attempt_ts > 0
        and now - _columns_last_attempt_ts < _COLUMNS_RETRY_COOLDOWN_SEC
    ):
        return

    if _columns_bg_task is not None and not _columns_bg_task.done():
        return

    _columns_last_attempt_ts = now

    try:
        _columns_bg_task = _spawn_tracked_task(
            _do_lazy_init_columns_migration(bot),
            label="bg-lazy-init-columns",
        )
        logger.debug(
            "🔧 v7.18.48 FIX-LAG-3: migration في background — "
            "الرسالة الحالية تمر بسرعة (bot=%s)",
            "yes" if bot is not None else "no")
    except Exception as e:
        logger.warning(
            "فشل spawn bg-lazy-init: %s — migration لن يعمل", e)


_dev_log_cache = None
_dev_log_cache_ts = 0.0
_dev_log_cache_lock = asyncio.Lock()


async def _get_dev_log_channel_cached():
    global _dev_log_cache, _dev_log_cache_ts
    now = time.monotonic()
    if _dev_log_cache is not None and now - _dev_log_cache_ts < DEV_LOG_CACHE_TTL:
        return _dev_log_cache
    async with _dev_log_cache_lock:
        now = time.monotonic()
        if _dev_log_cache is not None and now - _dev_log_cache_ts < DEV_LOG_CACHE_TTL:
            return _dev_log_cache
        getter = getattr(DB, 'get_dev_log_channel', None)
        if not callable(getter):
            getter = getattr(DB, 'get_log_channel', None)
        if not callable(getter):
            logger.debug(
                "_get_dev_log_channel_cached: DB لا يوفّر "
                "get_dev_log_channel — تخطّي")
            return _dev_log_cache
        try:
            ch = await getter()
            _dev_log_cache = ch
            _dev_log_cache_ts = now
            return ch
        except Exception as e:
            logger.warning("get_dev_log_channel_cached: %s", e)
            return _dev_log_cache


def _invalidate_dev_log_cache():
    global _dev_log_cache, _dev_log_cache_ts
    _dev_log_cache = None
    _dev_log_cache_ts = 0.0


_log_rate_tracker = defaultdict(
    lambda: deque(maxlen=LOG_RATE_LIMIT_PER_MIN))
_log_rate_lock = asyncio.Lock()
_log_rate_warn_last: Dict[Any, float] = {}
_LOG_RATE_WARN_COOLDOWN = 300.0

_dev_log_rate_tracker: deque = deque(maxlen=LOG_RATE_LIMIT_PER_MIN)
_dev_log_rate_lock = asyncio.Lock()


async def _can_send_log(chat_id) -> bool:
    async with _log_rate_lock:
        now = time.monotonic()
        tracker = _log_rate_tracker[chat_id]
        if (len(tracker) >= LOG_RATE_LIMIT_PER_MIN
                and now - tracker[0] < LOG_RATE_WINDOW_SEC):
            last = _log_rate_warn_last.get(chat_id, 0.0)
            if now - last >= _LOG_RATE_WARN_COOLDOWN:
                _log_rate_warn_last[chat_id] = now
            return False
        tracker.append(now)
        return True


async def _can_send_dev_log() -> bool:
    async with _dev_log_rate_lock:
        now = time.monotonic()
        if (len(_dev_log_rate_tracker) >= LOG_RATE_LIMIT_PER_MIN
                and now - _dev_log_rate_tracker[0] < LOG_RATE_WINDOW_SEC):
            return False
        _dev_log_rate_tracker.append(now)
        return True


async def _cleanup_log_rate_tracker():
    async with _log_rate_lock:
        now = time.monotonic()
        cutoff = LOG_RATE_WINDOW_SEC * 5
        stale = [
            cid for cid, dq in _log_rate_tracker.items()
            if (not dq) or (now - dq[-1] > cutoff)
        ]
        for cid in stale:
            _log_rate_tracker.pop(cid, None)
        stale_warn = [
            cid for cid, ts in _log_rate_warn_last.items()
            if now - ts > _LOG_RATE_WARN_COOLDOWN * 2
        ]
        for cid in stale_warn:
            _log_rate_warn_last.pop(cid, None)
        return len(stale)


async def _notify_dev_log(context, text):
    try:
        if not await _can_send_dev_log():
            return
    except Exception:
        pass
    try:
        log_ch = await _get_dev_log_channel_cached()
        if not log_ch:
            return
        ch_str = str(log_ch).strip()
        if not ch_str:
            return
        if ch_str.lstrip('-').isdigit():
            target = int(ch_str)
        elif ch_str.startswith('@'):
            target = ch_str
        elif ch_str.startswith(('https://', 'http://')):
            parsed = urlparse(ch_str)
            path_parts = [p for p in parsed.path.split('/') if p]
            if not path_parts:
                return
            if path_parts[0] == 'c' and len(path_parts) >= 2:
                try:
                    raw_id = int(path_parts[1])
                    target = int(f"-100{raw_id}")
                except (ValueError, TypeError):
                    return
            else:
                tail = path_parts[-1]
                if tail.startswith('@'):
                    tail = tail[1:]
                if tail.lstrip('-').isdigit():
                    target = int(tail)
                else:
                    target = f"@{tail}"
        else:
            target = f"@{ch_str}"
        await context.bot.send_message(
            chat_id=target, text=text, parse_mode='HTML',
            disable_web_page_preview=True)
    except Exception as e:
        logger.warning("🔔 _notify_dev_log FAILED: %s", e)


_running_log_tasks: set = set()
_log_dispatch_failures: int = 0


async def _dispatch_log(
    factory: Callable[[], Awaitable[Any]],
    label: str,
    *,
    retries: int = LOG_RETRY_ATTEMPTS,
):
    if _is_shutting_down():
        if inspect.iscoroutine(factory):
            try:
                factory.close()
            except Exception:
                pass
        return
    if not callable(factory):
        if inspect.iscoroutine(factory):
            try:
                factory.close()
            except Exception:
                pass
        return

    async def _runner():
        global _log_dispatch_failures
        max_attempts = max(1, retries)
        attempt = 0
        last_exc = None
        while attempt < max_attempts:
            attempt += 1
            try:
                await factory()
                return
            except asyncio.CancelledError:
                return
            except Exception as e:
                last_exc = e
                if attempt >= max_attempts:
                    break
                delay = LOG_RETRY_BASE_DELAY * attempt
                try:
                    await asyncio.sleep(delay)
                except asyncio.CancelledError:
                    return
        _log_dispatch_failures += 1
        logger.error(
            "❌ [%s] failed بعد %d محاولات: %s",
            label, max_attempts, last_exc)

    task = asyncio.create_task(_runner())
    _running_log_tasks.add(task)

    def _cleanup(t):
        _running_log_tasks.discard(t)

    task.add_done_callback(_cleanup)


async def _drain_tracked_tasks(
    tracked_tasks: set, timeout: float, label: str
) -> bool:
    """Cancel tracked work and retain references until every task is done."""
    tasks = set(tracked_tasks)
    if not tasks:
        return True
    for task in tasks:
        if not task.done():
            task.cancel()
    done, pending = await asyncio.wait(
        tasks, timeout=max(0.1, float(timeout))
    )
    tracked_tasks.difference_update(done)
    for task in done:
        try:
            error = task.exception()
        except asyncio.CancelledError:
            error = None
        if error is not None:
            logger.warning("%s task ended with error: %s", label, error)
    if pending:
        logger.error(
            "%s shutdown incomplete: %d task(s) remain active; "
            "references retained",
            label, len(pending),
        )
        return False
    return not tracked_tasks


async def shutdown_log_dispatcher(timeout: float = 5.0) -> bool:
    _mark_shutdown_started()
    return await _drain_tracked_tasks(
        _running_log_tasks, timeout, "log dispatcher"
    )


_running_bg_tasks: set = set()


def _spawn_tracked_task(coro, *, label: str = "bg-task"):
    if _is_shutting_down():
        try:
            if inspect.iscoroutine(coro):
                coro.close()
        except Exception:
            pass
        return None
    try:
        task = asyncio.create_task(coro)
    except Exception:
        return None
    try:
        task.set_name(label)
    except Exception:
        pass
    _running_bg_tasks.add(task)

    def _cleanup(t):
        _running_bg_tasks.discard(t)

    task.add_done_callback(_cleanup)
    return task


async def shutdown_bg_tasks(timeout: float = 3.0) -> bool:
    _mark_shutdown_started()
    return await _drain_tracked_tasks(
        _running_bg_tasks, timeout, "message background"
    )


_running_delete_tasks: set = set()


async def _delete_after_delay(bot, chat_id, message_id, delay=10, context=None):
    try:
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            await asyncio.wait_for(
                _safe_delete_message(
                    bot, chat_id, message_id,
                    context=context, notify_owner=False),
                timeout=15.0)
        except asyncio.TimeoutError:
            logger.warning(
                "⏱️ _delete_after_delay timeout | chat=%s msg=%s",
                chat_id, message_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        pass


def _spawn_delete_after_delay(bot, chat_id, message_id, delay=10, context=None):
    if _is_shutting_down():
        return
    try:
        d = float(delay)
    except (TypeError, ValueError):
        d = 0.0
    if d < 0:
        d = 0.0
    task = asyncio.create_task(
        _delete_after_delay(bot, chat_id, message_id, d, context=context))
    _running_delete_tasks.add(task)

    def _cleanup(t):
        _running_delete_tasks.discard(t)

    task.add_done_callback(_cleanup)


async def shutdown_delete_tasks(timeout: float = 3.0) -> bool:
    _mark_shutdown_started()
    return await _drain_tracked_tasks(
        _running_delete_tasks, timeout, "delayed delete"
    )


def register_shutdown_handlers(application):
    if getattr(application, '_msh_shutdown_registered', False):
        return
    try:
        original_post_shutdown = getattr(
            application, 'post_shutdown', None)

        async def _post_shutdown(app):
            _mark_shutdown_started()
            try:
                await shutdown_log_dispatcher(timeout=5.0)
            except Exception:
                pass
            try:
                await shutdown_bg_tasks(timeout=3.0)
            except Exception:
                pass
            try:
                await shutdown_delete_tasks(timeout=3.0)
            except Exception:
                pass
            # Detector executor shutdown is owned by bot.py after
            # Application.stop(); doing it here would duplicate or reorder it.
            if callable(original_post_shutdown):
                try:
                    await original_post_shutdown(app)
                except Exception as _e:
                    logger.debug("original post_shutdown: %s", _e)

        application.post_shutdown = _post_shutdown
        application._msh_shutdown_registered = True
        logger.info(
            "✅ register_shutdown_handlers: chained handlers; detector "
            "executor shutdown is managed by bot.py after Application.stop "
            "(helper=%s)",
            "yes" if _HAS_DET_SHUTDOWN_EXECUTOR else "no")
    except Exception as e:
        logger.warning("register_shutdown_handlers: %s", e)


async def _safe_invalidate(*keys):
    for key in keys:
        if not key:
            continue
        try:
            await internal_cache.invalidate(key)
        except Exception:
            pass


async def _invalidate_banned_words_cache(chat_id=None) -> bool:
    try:
        from utils import invalidate_banned_words_cache_async as _inv
        result = _inv(chat_id)
        if asyncio.iscoroutine(result):
            await result
        return True
    except ImportError:
        pass
    except Exception:
        pass
    try:
        from utils import invalidate_banned_words_cache as _inv2
        result = _inv2(chat_id) if chat_id is not None else _inv2()
        if asyncio.iscoroutine(result):
            await result
        return True
    except ImportError:
        pass
    except Exception:
        pass
    try:
        from cache import banned_words_cache
        if hasattr(banned_words_cache, 'invalidate'):
            result = banned_words_cache.invalidate(chat_id)
            if asyncio.iscoroutine(result):
                await result
            return True
    except ImportError:
        pass
    except Exception:
        pass
    return False


_VIOLATION_LABELS_AR = {
    'forwarded': '↩️ رسالة مُعاد توجيهها',
    'link': '🔗 رابط', 'mention': '📢 منشن',
    'banned_word': '🚫 كلمة محظورة',
    'max_len': '📏 طول زائد', 'video': '🎬 فيديو',
    'photo': '📷 صورة', 'audio': '🎵 صوت',
    'voice': '🎤 فويس', 'sticker': '🖼️ ملصق',
    'document': '📄 ملف', 'animation': '🎞️ أنيميشن',
    'video_note': '🎥 فيديو نوت',
    'postbot_pattern': '🤖 نمط Post Bot',
    'postbot_forward': '📰 Post Bot (محوّل)',
    'spam_score': '🚫 رسالة Spam',
    'at_channel': '📢 منشن قناة',
    'tg_scheme': '🔗 رابط Telegram',
    'button_link': '🔘 زر برابط',
    'vcard_url': '📇 بطاقة اتصال',
    'venue_url': '📍 موقع',
    'email': '📧 بريد إلكتروني',
    'poll_link': '📊 رابط في استفتاء',
    'antiflood': '🌊 فيضان رسائل',
    'flood': '🌊 فيضان رسائل',
}

_FORWARD_TYPE_LABELS_AR = {
    'user': '👤 مستخدم', 'hidden_user': '👻 مستخدم مخفي',
    'chat': '👥 مجموعة', 'channel': '📢 قناة',
    'protected': '🛡️ محتوى محمي',
    'protected_any': '🛡️ محتوى محمي',
}

_PENALTY_LABELS_AR = {
    'ban': '🚫 حظر', 'mute': '🔇 كتم', 'kick': '👢 طرد',
    'restrict': '🔒 تقييد', 'warn': '⚠️ تحذير',
    'unban': '✅ فك حظر',
}

_DEFAULT_VIOLATION_MESSAGES = {
    'link': '🚫 يُمنع إرسال الروابط في هذه المجموعة',
    'mention': '🚫 يُمنع المنشن في هذه المجموعة',
    'banned_word': '🚫 تحتوي رسالتك على كلمة محظورة',
    'max_len': '📏 رسالتك تتجاوز الحد الأقصى للطول',
    'forwarded': '↩️ يُمنع إعادة توجيه الرسائل هنا',
    'video': '🎬 يُمنع إرسال مقاطع الفيديو هنا',
    'audio': '🎵 يُمنع إرسال الملفات الصوتية هنا',
    'voice': '🎤 يُمنع إرسال الرسائل الصوتية هنا',
    'animation': '🎞️ يُمنع إرسال الأنيميشن هنا',
    'document': '📄 يُمنع إرسال الملفات هنا',
    'sticker': '🖼️ يُمنع إرسال الملصقات هنا',
    'photo': '📷 يُمنع إرسال الصور هنا',
    'video_note': '🎥 يُمنع إرسال فيديو نوت هنا',
    'postbot_pattern': '🤖 رُصدت رسالتك كنمط Post Bot مزعج',
    'postbot_forward': '📰 يُمنع نشر رسائل Post Bot',
    'spam_score': '🚫 رُصدت رسالتك كرسالة دعائية/Spam',
    'service': '🗑️ رسائل الخدمة محذوفة تلقائياً',
    'at_channel': '📢 يُمنع منشن القنوات هنا',
    'tg_scheme': '🔗 يُمنع إرسال روابط Telegram هنا',
    'button_link': '🔘 يُمنع إرسال أزرار بروابط',
    'vcard_url': '📇 يُمنع إرسال بطاقات اتصال تحوي روابط',
    'venue_url': '📍 يُمنع إرسال المواقع الجغرافية',
    'email': '📧 يُمنع إرسال البريد الإلكتروني هنا',
    'poll_link': '📊 يُمنع إرسال استفتاءات بروابط',
    'antiflood': '🌊 يُمنع إرسال رسائل بسرعة (فيضان)',
    'flood': '🌊 يُمنع إرسال رسائل بسرعة (فيضان)',
}


def _format_duration(seconds):
    if not seconds or seconds <= 0:
        return "دائم"
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return "—"
    days = seconds // 86400
    hours = (seconds % 86400) // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    parts = []
    if days:
        parts.append(f"{days} يوم")
    if hours:
        parts.append(f"{hours} ساعة")
    if minutes:
        parts.append(f"{minutes} دقيقة")
    if secs and not parts:
        parts.append(f"{secs} ثانية")
    return " و ".join(parts) if parts else f"{seconds} ثانية"


async def notify_group_log(context, chat_id, text, disable_preview=True):
    try:
        channel_id = await _get_group_log_channel_cached(chat_id)
        if not channel_id:
            return False
        if isinstance(channel_id, str) and channel_id.lstrip('-').isdigit():
            channel_id = int(channel_id)
        await context.bot.send_message(
            chat_id=channel_id, text=text, parse_mode='HTML',
            disable_web_page_preview=disable_preview)
        return True
    except BadRequest as e:
        err = str(e).lower()
        if "chat not found" in err:
            logger.error("❌ group_log: قناة غير موجودة | %s", chat_id)
            _invalidate_group_log_cache(chat_id)
        elif "not enough rights" in err or "bot is not a member" in err:
            logger.error("❌ group_log: البوت ليس عضواً | %s", chat_id)
            _invalidate_group_log_cache(chat_id)
        return False
    except Exception as e:
        logger.error("❌ group_log FAILED: %s", e)
        return False


def _build_delete_log_text(
    chat_id, user_id, user_first_name, user_username,
    violation_type, forward_info=None, message_preview=None,
    is_anonymous=False,
):
    label = _VIOLATION_LABELS_AR.get(violation_type, violation_type)
    if is_anonymous:
        user_display_lnk = "👻 <b>مشرف مجهول</b>"
    else:
        user_display = escape(user_first_name or 'User')
        if user_username:
            user_display_lnk = (
                f"<a href='tg://user?id={user_id}'>"
                f"{user_display}</a> (@{escape(user_username)})")
        else:
            user_display_lnk = (
                f"<a href='tg://user?id={user_id}'>{user_display}</a>")
    lines = [
        "🗑️ <b>حذف رسالة</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📌 النوع: {label}",
        f"👤 المستخدم: {user_display_lnk}",
    ]
    if is_anonymous:
        lines.append(f"🆔 مصدر الإرسال: <code>{user_id}</code>")
        lines.append(f"🆔 المجموعة: <code>{chat_id}</code>")
    else:
        lines.append(f"🆔 المعرّف: <code>{user_id}</code>")
    if message_preview:
        preview = message_preview.strip().replace("\n", " ")
        if len(preview) > _GROUP_LOG_PREVIEW_LENGTH:
            preview = preview[:_GROUP_LOG_PREVIEW_LENGTH] + "…"
        lines.append(f"💬 النص: <i>{escape(preview)}</i>")
    if forward_info:
        ftype = forward_info.get('type') or '؟'
        ftype_label = _FORWARD_TYPE_LABELS_AR.get(ftype, ftype)
        lines.append("")
        lines.append("📤 <b>المصدر:</b>")
        lines.append(f"   • النوع: {ftype_label}")
        fname = forward_info.get('name')
        if fname:
            fname_str = str(fname)
            if len(fname_str) > 60:
                fname_str = fname_str[:60] + "…"
            lines.append(f"   • الاسم: {escape(fname_str)}")
        if forward_info.get('id'):
            lines.append(
                f"   • المعرّف: <code>{forward_info['id']}</code>")
    try:
        now_str = TimeUtils.mecca_now().strftime('%Y-%m-%d %H:%M:%S')
    except Exception:
        now_str = _utc_now_str()
    lines.append("")
    lines.append(f"🕐 {now_str}")
    return "\n".join(lines)


def _build_penalty_log_text(
    chat_id, target_user_id, target_first_name, target_username,
    penalty_type, duration_seconds, source="auto",
    violation_type=None, moderator_id=None, moderator_name=None,
):
    ptype_label = _PENALTY_LABELS_AR.get(penalty_type, penalty_type)
    target_display = escape(target_first_name or 'User')
    if target_username:
        target_lnk = (
            f"<a href='tg://user?id={target_user_id}'>"
            f"{target_display}</a> (@{escape(target_username)})")
    else:
        target_lnk = (
            f"<a href='tg://user?id={target_user_id}'>{target_display}</a>")
    source_label = "🤖 تلقائي" if source == "auto" else "👮 يدوي"
    lines = [
        ptype_label,
        "━━━━━━━━━━━━━━━━━━━━",
        f"🎯 العقوبة: <b>{ptype_label}</b>",
        f"⏱️ المدة: {_format_duration(duration_seconds)}",
        f"📊 المصدر: {source_label}",
        "",
        f"👤 المستهدف: {target_lnk}",
        f"🆔 المعرّف: <code>{target_user_id}</code>",
    ]
    if source == "auto" and violation_type:
        vlabel = _VIOLATION_LABELS_AR.get(violation_type, violation_type)
        lines.append(f"⚠️ المخالفة: {vlabel}")
    if source == "manual" and moderator_id:
        mod_display = escape(moderator_name or "Admin")
        lines.append("")
        lines.append(
            f"👮 المشرف: <a href='tg://user?id={moderator_id}'>"
            f"{mod_display}</a>")
    lines.append(f"💬 المجموعة: <code>{chat_id}</code>")
    try:
        now_str = TimeUtils.mecca_now().strftime('%Y-%m-%d %H:%M:%S')
    except Exception:
        now_str = _utc_now_str()
    lines.append("")
    lines.append(f"🕐 {now_str}")
    return "\n".join(lines)


async def _notify_group_log_penalty(
    context, chat_id, target_user_id, target_first_name, target_username,
    penalty_type, duration_seconds, source="auto",
    violation_type=None, moderator_id=None, moderator_name=None,
):
    if not FEATURE_LOG_PENALTIES:
        return
    try:
        text = _build_penalty_log_text(
            chat_id, target_user_id, target_first_name,
            target_username, penalty_type, duration_seconds,
            source, violation_type, moderator_id, moderator_name)
        await _dispatch_log(
            partial(notify_group_log, context, chat_id, text),
            label=f"penalty-{penalty_type}")
    except Exception as e:
        logger.warning("⚠️ _notify_group_log_penalty: %s", e)


_delete_failure_counter: Dict[int, Tuple[int, float]] = {}
_delete_failure_counter_lock = asyncio.Lock()

_delete_failure_notified: Dict[int, float] = {}
_DELETE_FAILURE_NOTIFY_COOLDOWN = 3600.0
_delete_failure_notify_lock = asyncio.Lock()

_DELETE_IGNORED_PATTERNS = (
    "message to delete not found",
    "message identifier is not specified",
    "message is not found",
)

_DELETE_PERMISSION_PATTERNS = (
    "not enough rights",
    "have no rights",
    "bot is not a member",
    "chat_admin_required",
    "message can't be deleted",
)

_MEDIA_SETTINGS_MAP = (
    ('video', 'delete_videos', 'video'),
    ('audio', 'delete_audio', 'audio'),
    ('voice', 'delete_voice', 'voice'),
    ('animation', 'delete_animation', 'animation'),
    ('document', 'delete_documents', 'document'),
    ('sticker', 'delete_stickers', 'sticker'),
    ('photo', 'delete_photos', 'photo'),
    ('video_note', 'delete_video_note', 'video_note'),
)


def _is_delete_ignore_error(exc) -> bool:
    try:
        s = str(exc).lower()
        return any(p in s for p in _DELETE_IGNORED_PATTERNS)
    except Exception:
        return False


def _is_delete_permission_error(exc) -> bool:
    try:
        s = str(exc).lower()
        return any(p in s for p in _DELETE_PERMISSION_PATTERNS)
    except Exception:
        return False


async def _record_delete_failure(chat_id) -> bool:
    try:
        async with _delete_failure_counter_lock:
            now = time.monotonic()
            cnt, first_ts = _delete_failure_counter.get(chat_id, (0, now))
            if now - first_ts > _DELETE_FAILURE_NOTIFY_WINDOW:
                cnt = 0
                first_ts = now
            cnt += 1
            _delete_failure_counter[chat_id] = (cnt, first_ts)
            if len(_delete_failure_counter) > 5000:
                stale = [
                    k for k, (_, ts) in _delete_failure_counter.items()
                    if now - ts > _DELETE_FAILURE_NOTIFY_WINDOW * 2
                ]
                for k in stale:
                    _delete_failure_counter.pop(k, None)
            return cnt >= _DELETE_FAILURE_NOTIFY_THRESHOLD
    except Exception:
        return False


async def _notify_delete_permission_failure(context, chat_id):
    try:
        async with _delete_failure_notify_lock:
            now = time.monotonic()
            last = _delete_failure_notified.get(chat_id, 0.0)
            if now - last < _DELETE_FAILURE_NOTIFY_COOLDOWN:
                return
            _delete_failure_notified[chat_id] = now
            # v7.18.60: log confirmation عند trigger الفعلي
            logger.warning(
                "🔔 DELETE-PERM-NOTIFY triggered | chat=%s "
                "(cooldown=%ds)",
                chat_id, int(_DELETE_FAILURE_NOTIFY_COOLDOWN))
            if len(_delete_failure_notified) > 5000:
                stale = [
                    k for k, ts in _delete_failure_notified.items()
                    if now - ts > _DELETE_FAILURE_NOTIFY_COOLDOWN * 2
                ]
                for k in stale:
                    _delete_failure_notified.pop(k, None)
        owner_id = int(getattr(CONFIG, 'PRIMARY_OWNER_ID', 0) or 0)
        if not owner_id:
            return
        msg = (
            "⚠️ <b>تحذير — تعذّر حذف الرسائل!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"البوت لا يستطيع حذف الرسائل في المجموعة "
            f"<code>{chat_id}</code>.\n\n"
            "🔴 <b>عقوبات الحماية لن تُطبَّق فعلياً</b>.\n\n"
            "✅ <b>الحل:</b>\n"
            "1. ارفع البوت لمشرف في المجموعة\n"
            "2. امنحه صلاحية <code>can_delete_messages</code>\n"
        )
        try:
            await safe_send(context.bot, owner_id, msg, parse_mode='HTML')
        except Exception as e:
            logger.warning(
                "_notify_delete_permission_failure: %s", e)
    except Exception:
        pass


# ═════════════════════════════════════════════════════════════════════
# v7.18.60 FIX-PERM-AWARE-DELETE
# ═════════════════════════════════════════════════════════════════════
_MODERATION_STAGE_WARN_MS = 250.0


def _log_moderation_stage(stage, started, chat_id, violation_type):
    """Log slow moderation awaits without changing their control flow."""
    elapsed_ms = (time.monotonic() - started) * 1000.0
    if elapsed_ms >= _MODERATION_STAGE_WARN_MS:
        logger.warning(
            "⏱️ MODERATION-STAGE %s=%.0fms | chat=%s violation=%s",
            stage, elapsed_ms, chat_id, violation_type)
    return elapsed_ms


# Cache only confirmed Telegram permission results. Transient API failures are
# UNKNOWN (None), never a cached denial that suppresses deletion for 5 minutes.
_bot_delete_perm_cache: Dict[int, Tuple[bool, float]] = {}
_bot_delete_perm_inflight: Dict[int, "asyncio.Task"] = {}
_bot_delete_perm_global_generation = 0
_bot_delete_perm_chat_generation: Dict[int, int] = {}
_BOT_DELETE_PERM_TTL = 300.0
_BOT_DELETE_PERM_MAX = 2000


async def _fetch_bot_delete_permission(bot, chat_id: int) -> bool:
    me = await asyncio.wait_for(
        bot.get_chat_member(chat_id, bot.id),
        timeout=5.0,
    )
    status = getattr(me, 'status', None)
    if status in ('administrator', 'creator'):
        return bool(getattr(me, 'can_delete_messages', False))
    return False


async def _check_bot_can_delete(bot, chat_id: int) -> Optional[bool]:
    """
    Return True/False only for a confirmed Telegram response; None means
    permission could not be checked and deletion should be attempted normally.
    Concurrent messages in one chat share a single in-flight API request.
    """
    now = time.monotonic()
    try:
        cid = int(chat_id)
    except (TypeError, ValueError):
        return False

    entry = _bot_delete_perm_cache.get(cid)
    if entry is not None:
        cached_val, cached_at = entry
        if now - cached_at < _BOT_DELETE_PERM_TTL:
            return cached_val
        _bot_delete_perm_cache.pop(cid, None)

    generation = (
        _bot_delete_perm_global_generation,
        _bot_delete_perm_chat_generation.get(cid, 0),
    )
    task = _bot_delete_perm_inflight.get(cid)
    if task is None:
        task = asyncio.create_task(_fetch_bot_delete_permission(bot, cid))
        _bot_delete_perm_inflight[cid] = task

    cache_allowed = False
    try:
        can_delete = await asyncio.shield(task)
    except asyncio.CancelledError:
        # A cancelled shared request means the cache was invalidated. Preserve
        # cancellation of the current message handler itself.
        if task.cancelled():
            return None
        raise
    except asyncio.TimeoutError:
        logger.debug("_check_bot_can_delete(%s): timeout 5s", cid)
        can_delete = None
    except Exception as exc:
        logger.debug("_check_bot_can_delete(%s): %s", cid, exc)
        can_delete = None
    finally:
        cache_allowed = generation == (
            _bot_delete_perm_global_generation,
            _bot_delete_perm_chat_generation.get(cid, 0),
        )
        if task.done() and _bot_delete_perm_inflight.get(cid) is task:
            _bot_delete_perm_inflight.pop(cid, None)

    if not cache_allowed:
        return None
    if can_delete is None:
        logger.warning(
            "DELETE-PERM-CHECK-UNKNOWN | chat=%s | attempting Telegram delete",
            cid,
        )
        return None

    if len(_bot_delete_perm_cache) >= _BOT_DELETE_PERM_MAX:
        try:
            oldest = sorted(
                _bot_delete_perm_cache.items(),
                key=lambda kv: kv[1][1],
            )[:max(1, _BOT_DELETE_PERM_MAX // 5)]
            for key, _ in oldest:
                _bot_delete_perm_cache.pop(key, None)
        except Exception:
            pass
    _bot_delete_perm_cache[cid] = (bool(can_delete), time.monotonic())
    return bool(can_delete)


def invalidate_bot_delete_perm_cache(
    chat_id: Optional[int] = None,
) -> None:
    """Invalidate cached and in-flight delete-permission checks."""
    global _bot_delete_perm_global_generation
    try:
        if chat_id is None:
            _bot_delete_perm_global_generation += 1
            _bot_delete_perm_cache.clear()
            pending = list(_bot_delete_perm_inflight.values())
            _bot_delete_perm_inflight.clear()
        else:
            cid = int(chat_id)
            _bot_delete_perm_chat_generation[cid] = (
                _bot_delete_perm_chat_generation.get(cid, 0) + 1
            )
            _bot_delete_perm_cache.pop(cid, None)
            task = _bot_delete_perm_inflight.pop(cid, None)
            pending = [task] if task is not None else []
        for task in pending:
            if not task.done():
                task.cancel()
    except Exception:
        pass
    try:
        from utils import invalidate_bot_perms_cache
        invalidate_bot_perms_cache(chat_id)
    except Exception:
        pass


async def _safe_delete_message(
    bot, chat_id, message_id, *,
    context=None, notify_owner=True,
) -> bool:
    try:
        await bot.delete_message(chat_id, message_id)
        logger.info("✅ DELETE OK | chat=%s msg=%s", chat_id, message_id)
        return True
    except BadRequest as e:
        if _is_delete_permission_error(e):
            logger.error(
                "❌ DELETE FAILED (perm) | chat=%s msg=%s",
                chat_id, message_id)
            if notify_owner and context is not None:
                try:
                    should_notify = await _record_delete_failure(chat_id)
                    if should_notify:
                        _spawn_tracked_task(
                            _notify_delete_permission_failure(
                                context, chat_id),
                            label="delete-perm-notify")
                except Exception:
                    pass
            return False
        if _is_delete_ignore_error(e):
            return True
        logger.warning(
            "⚠️ DELETE failed | chat=%s msg=%s", chat_id, message_id)
        return False
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if _is_delete_permission_error(e):
            if notify_owner and context is not None:
                try:
                    should_notify = await _record_delete_failure(chat_id)
                    if should_notify:
                        _spawn_tracked_task(
                            _notify_delete_permission_failure(
                                context, chat_id),
                            label="delete-perm-notify")
                except Exception:
                    pass
            return False
        if _is_delete_ignore_error(e):
            return True
        logger.warning(
            "⚠️ DELETE failed | chat=%s msg=%s | %s",
            chat_id, message_id, e)
        return False


_PROTECTED_FORWARD_HINTS = (
    "محولة من", "محوّل من", "محوله من",
    "تم التحويل من", "المعاد توجيهها من",
    "Forwarded from", "من قناة",
)


def _has_forward_hint(text) -> bool:
    if not text:
        return False
    head = text[:250]
    tail = text[-250:] if len(text) > 250 else text
    for hint in _PROTECTED_FORWARD_HINTS:
        if hint in head or hint in tail:
            return True
    return False


def is_forwarded(
    message, *, allow_protected_fallback=False, allow_protected_any=False,
) -> bool:
    if message is None:
        return False
    for attr in (
        'forward_origin', 'forward_date', 'forward_from',
        'forward_from_chat', 'forward_sender_name',
    ):
        if getattr(message, attr, None) is not None:
            return True
    is_protected = _as_bool(
        getattr(message, 'has_protected_content', False), False)
    is_auto = _as_bool(
        getattr(message, 'is_automatic_forward', False), False)
    if allow_protected_any and is_protected and not is_auto:
        return True
    if allow_protected_fallback and is_protected:
        caption = (
            getattr(message, 'caption', None)
            or getattr(message, 'text', None)
            or "")
        if _has_forward_hint(caption):
            return True
    return False


def get_forward_detection_reason(message) -> Dict[str, Any]:
    if message is None:
        return {"error": "message is None"}
    fields = {}
    for name in (
        'forward_origin', 'forward_date', 'forward_from',
        'forward_from_chat', 'forward_sender_name',
    ):
        value = getattr(message, name, None)
        fields[name] = {
            "present": value is not None,
            "type": type(value).__name__ if value is not None else None,
            "repr_short": str(value)[:80] if value is not None else None,
        }
    any_present = any(f["present"] for f in fields.values())
    protected = _as_bool(
        getattr(message, 'has_protected_content', False), False)
    caption = (
        getattr(message, 'caption', None)
        or getattr(message, 'text', None)
        or "")
    hint = _has_forward_hint(caption) if protected else False
    auto_fwd = _as_bool(
        getattr(message, 'is_automatic_forward', False), False)
    return {
        "is_forwarded": any_present,
        "is_protected": protected,
        "has_hint": hint,
        "has_automatic_forward": auto_fwd,
        "fields": fields,
        "has_message_origin_module": _HAS_MESSAGE_ORIGIN,
    }


def _extract_legacy_forward_info(message):
    try:
        fwd_from = getattr(message, 'forward_from', None)
        fwd_from_chat = getattr(message, 'forward_from_chat', None)
        fwd_sender_name = getattr(message, 'forward_sender_name', None)
        fwd_date = getattr(message, 'forward_date', None)
        fwd_signature = getattr(message, 'forward_signature', None)
        if fwd_from is not None:
            try:
                full_name = (
                    getattr(fwd_from, 'full_name', None)
                    or getattr(fwd_from, 'first_name', None)
                    or "")
            except Exception:
                full_name = ""
            return {
                'type': 'user',
                'id': getattr(fwd_from, 'id', None),
                'name': full_name or str(getattr(fwd_from, 'id', 'User')),
                'date': fwd_date, 'signature': None, 'message_id': None,
            }
        if fwd_from_chat is not None:
            chat_type = getattr(fwd_from_chat, 'type', '') or ''
            is_channel = chat_type == 'channel'
            return {
                'type': 'channel' if is_channel else 'chat',
                'id': getattr(fwd_from_chat, 'id', None),
                'name': (
                    getattr(fwd_from_chat, 'title', None)
                    or getattr(fwd_from_chat, 'username', None)
                    or str(getattr(fwd_from_chat, 'id', 'Chat'))),
                'date': fwd_date, 'signature': fwd_signature,
                'message_id': None,
            }
        if fwd_sender_name:
            return {
                'type': 'hidden_user', 'id': None,
                'name': str(fwd_sender_name), 'date': fwd_date,
                'signature': None, 'message_id': None,
            }
    except Exception:
        pass
    return None


def extract_forward_info(message):
    if message is None:
        return None
    origin = getattr(message, 'forward_origin', None)
    if origin is not None and _HAS_MESSAGE_ORIGIN:
        try:
            if isinstance(origin, MessageOriginUser):
                user = origin.sender_user
                try:
                    name = (
                        getattr(user, 'full_name', None)
                        or getattr(user, 'first_name', None)
                        or str(getattr(user, 'id', 'User')))
                except Exception:
                    name = str(getattr(user, 'id', 'User'))
                return {
                    'type': 'user', 'id': getattr(user, 'id', None),
                    'name': name, 'date': getattr(origin, 'date', None),
                    'signature': None, 'message_id': None,
                }
            if isinstance(origin, MessageOriginHiddenUser):
                name = (
                    getattr(origin, 'sender_user_name', None)
                    or "Hidden User")
                return {
                    'type': 'hidden_user', 'id': None,
                    'name': name,
                    'date': getattr(origin, 'date', None),
                    'signature': None, 'message_id': None,
                }
            if isinstance(origin, MessageOriginChat):
                chat = origin.sender_chat
                return {
                    'type': 'chat', 'id': getattr(chat, 'id', None),
                    'name': (
                        getattr(chat, 'title', None)
                        or getattr(chat, 'username', None)
                        or str(getattr(chat, 'id', 'Chat'))),
                    'date': getattr(origin, 'date', None),
                    'signature': getattr(
                        origin, 'author_signature', None),
                    'message_id': None,
                }
            if isinstance(origin, MessageOriginChannel):
                chat = origin.chat
                return {
                    'type': 'channel', 'id': getattr(chat, 'id', None),
                    'name': (
                        getattr(chat, 'title', None)
                        or getattr(chat, 'username', None)
                        or str(getattr(chat, 'id', 'Channel'))),
                    'date': getattr(origin, 'date', None),
                    'signature': getattr(
                        origin, 'author_signature', None),
                    'message_id': getattr(origin, 'message_id', None),
                }
        except Exception as _e:
            logger.debug(
                "extract_forward_info isinstance path: %s", _e)
            try:
                _chat = (
                    getattr(origin, 'chat', None)
                    or getattr(origin, 'sender_chat', None))
                if _chat is not None:
                    return {
                        'type': 'channel_or_chat',
                        'id': getattr(_chat, 'id', None),
                        'name': (
                            getattr(_chat, 'title', None)
                            or getattr(_chat, 'username', None)
                            or str(getattr(_chat, 'id', '?'))),
                        'date': getattr(origin, 'date', None),
                        'signature': None, 'message_id': None,
                    }
            except Exception:
                pass
    info = _extract_legacy_forward_info(message)
    if info:
        return info
    is_protected = _as_bool(
        getattr(message, 'has_protected_content', False), False)
    if is_protected:
        caption = (
            getattr(message, 'caption', None)
            or getattr(message, 'text', None)
            or "")
        if _has_forward_hint(caption):
            return {
                'type': 'protected', 'id': None,
                'name': '🛡️ محتوى محمي (forward مخفي)',
                'date': None, 'signature': None, 'message_id': None,
            }
        return {
            'type': 'protected_any', 'id': None,
            'name': '🛡️ محتوى محمي',
            'date': None, 'signature': None, 'message_id': None,
        }
    return None


def get_forward_info(message) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "is_forwarded": False, "origin_type": None,
        "original_chat_id": None, "original_message_id": None,
        "original_user_id": None, "original_username": None,
        "original_name": None, "origin_date": None,
        "sender_chat_id": None, "sender_chat_title": None,
        "is_automatic_forward": False,
    }
    if message is None:
        return result
    try:
        sender_chat = getattr(message, "sender_chat", None)
        if sender_chat is not None:
            result["sender_chat_id"] = getattr(sender_chat, "id", None)
            result["sender_chat_title"] = (
                getattr(sender_chat, "title", None)
                or getattr(sender_chat, "username", None))
        result["is_automatic_forward"] = bool(
            getattr(message, "is_automatic_forward", False))
        origin = getattr(message, "forward_origin", None)
        if origin is None:
            legacy = _extract_legacy_forward_info(message)
            if legacy:
                result["is_forwarded"] = True
                result["origin_type"] = legacy.get("type")
                result["original_user_id"] = legacy.get("id")
                result["original_name"] = legacy.get("name")
                result["origin_date"] = legacy.get("date")
            return result
        result["is_forwarded"] = True
        result["origin_date"] = getattr(origin, "date", None)
        if isinstance(origin, MessageOriginChannel):
            result["origin_type"] = "channel"
            result["original_chat_id"] = getattr(
                origin.chat, "id", None)
            result["original_message_id"] = getattr(
                origin, "message_id", None)
            result["original_username"] = getattr(
                origin.chat, "username", None)
            result["original_name"] = getattr(
                origin.chat, "title", None)
        elif isinstance(origin, MessageOriginUser):
            result["origin_type"] = "user"
            user = origin.sender_user
            result["original_user_id"] = getattr(user, "id", None)
            result["original_username"] = getattr(
                user, "username", None)
            result["original_name"] = (
                getattr(user, "full_name", None)
                or getattr(user, "first_name", None))
        elif isinstance(origin, MessageOriginChat):
            result["origin_type"] = "chat"
            chat = origin.sender_chat
            result["original_chat_id"] = getattr(chat, "id", None)
            result["original_name"] = (
                getattr(chat, "title", None)
                or getattr(chat, "username", None))
        elif isinstance(origin, MessageOriginHiddenUser):
            result["origin_type"] = "hidden_user"
            result["original_name"] = (
                getattr(origin, "sender_user_name", None)
                or "Hidden User")
        else:
            result["origin_type"] = type(origin).__name__
    except Exception as e:
        logger.debug("get_forward_info error: %s", e)
    return result


def _is_postbot_forward(message) -> Tuple[bool, Optional[Dict[str, Any]]]:
    if message is None or not _FORCE_DELETE_POSTBOT_FORWARDS:
        return False, None
    try:
        info = get_forward_info(message)
        if not info.get("is_forwarded") and not info.get("sender_chat_id"):
            return False, None
        sender_id = info.get("sender_chat_id")
        if sender_id is not None:
            if _normalize_tg_id(sender_id) in _POSTBOT_RAW_IDS:
                return True, {
                    "type": "channel", "id": sender_id,
                    "name": info.get("sender_chat_title"),
                }
        sender_title = info.get("sender_chat_title") or ""
        if _is_postbot_channel_name(sender_title):
            return True, {
                "type": "channel", "id": sender_id,
                "name": sender_title,
            }
        ftype = (info.get("origin_type") or "").lower()
        if ftype not in (
            "channel", "chat", "user", "hidden_user",
            "protected", "protected_any",
        ):
            return False, None
        for id_key in ("original_chat_id", "original_user_id"):
            oid = info.get(id_key)
            if oid is None:
                continue
            if _normalize_tg_id(oid) in _POSTBOT_RAW_IDS:
                return True, {
                    "type": ftype, "id": oid,
                    "name": info.get("original_name"),
                    "message_id": info.get("original_message_id"),
                }
        name = info.get("original_name") or ""
        if _is_postbot_channel_name(name):
            return True, {
                "type": ftype,
                "id": info.get("original_chat_id")
                or info.get("original_user_id"),
                "name": name,
                "message_id": info.get("original_message_id"),
            }
    except Exception as e:
        logger.debug("_is_postbot_forward error: %s", e)
    return False, None


async def _notify_admin_about_forward(context, admin_id, info):
    if not info or not admin_id:
        return
    try:
        type_labels = {
            'user': '👤 مستخدم',
            'hidden_user': '👻 مستخدم مخفي',
            'chat': '👥 مجموعة', 'channel': '📢 قناة',
            'protected': '🛡️ محتوى محمي',
            'protected_any': '🛡️ محتوى محمي',
        }
        label = type_labels.get(
            info.get('type', ''), f"❔ {info.get('type')}")
        lines = [
            "↩️ <b>رسالة مُعاد توجيهها</b>",
            "", f"📌 النوع: {label}",
        ]
        if info.get('id'):
            lines.append(
                f"🆔 المصدر: <code>{info['id']}</code>")
        if info.get('name'):
            lines.append(
                f"📛 الاسم: {escape(str(info['name']))}")
        if info.get('message_id'):
            lines.append(
                f"🔢 رقم الرسالة: <code>{info['message_id']}</code>")
        if info.get('date'):
            lines.append(
                f"📅 التاريخ: <code>{info['date']}</code>")
        await safe_send(
            context.bot, admin_id, "\n".join(lines),
            parse_mode='HTML')
    except Exception:
        pass


def _should_notify_forward(context, chat_id) -> bool:
    try:
        bot_data = getattr(context, 'bot_data', None)
        if not isinstance(bot_data, dict):
            return False
        key = f"_forward_notify_{chat_id}"
        now = time.monotonic()
        last = bot_data.get(key, 0.0)
        if not isinstance(last, (int, float)):
            last = 0.0
        if now - last < _FORWARD_NOTIFY_COOLDOWN_SECONDS:
            return False
        fwd_keys = [
            k for k in bot_data.keys()
            if isinstance(k, str) and k.startswith("_forward_notify_")
        ]
        if len(fwd_keys) >= _FORWARD_NOTIFY_MAX_KEYS:
            try:
                sorted_keys = sorted(
                    fwd_keys,
                    key=lambda k: bot_data.get(k, 0.0)
                    if isinstance(bot_data.get(k), (int, float))
                    else 0.0)
            except Exception:
                sorted_keys = fwd_keys
            remove_count = max(1, len(sorted_keys) // 4)
            for k in sorted_keys[:remove_count]:
                bot_data.pop(k, None)
        bot_data[key] = now
        return True
    except Exception:
        return False


async def _invalidate_after_channel_change(
    user_id, channel_db_id=None, invalidate_posts=True,
):
    keys = [
        f"start_data_{user_id}", f"user_{user_id}",
        f"user_{user_id}_True", f"user_{user_id}_False",
        f"channels_{user_id}",
    ]
    if channel_db_id is not None:
        keys.append(f"channel_info_{channel_db_id}")
    await _safe_invalidate(*keys)
    try:
        from cache import invalidate_user_cache
        await invalidate_user_cache(user_id)
    except Exception:
        pass
    if invalidate_posts and channel_db_id is not None:
        try:
            await posts_cache.invalidate(channel_db_id)
        except Exception:
            pass


class GroupRateLimiterManager:
    _limiters: Dict[int, Any] = {}
    _last_access: Dict[int, float] = {}
    _lock = asyncio.Lock()
    MAX_SIZE = MAX_GROUP_LIMITERS_CACHE

    @classmethod
    async def get(cls, chat_id):
        async with cls._lock:
            now = time.monotonic()
            if len(cls._limiters) >= cls.MAX_SIZE and chat_id not in cls._limiters:
                sorted_items = sorted(
                    cls._last_access.items(), key=lambda item: item[1])
                to_remove = sorted_items[: max(1, cls.MAX_SIZE // 5)]
                for cid, _ in to_remove:
                    cls._limiters.pop(cid, None)
                    cls._last_access.pop(cid, None)
            if chat_id not in cls._limiters:
                cls._limiters[chat_id] = RateLimiter(
                    max_concurrent=5, max_per_second=10)
            cls._last_access[chat_id] = now
            return cls._limiters[chat_id]

    @classmethod
    async def periodic_cleanup_task(cls):
        while True:
            try:
                await asyncio.sleep(CACHE_CLEANUP_INTERVAL)
                now = time.monotonic()
                async with cls._lock:
                    to_remove = [
                        cid for cid, ts in cls._last_access.items()
                        if now - ts > 7200
                    ]
                    for cid in to_remove:
                        cls._limiters.pop(cid, None)
                        cls._last_access.pop(cid, None)
                await _cleanup_log_rate_tracker()
                await _cleanup_delete_failure_counter()
                try:
                    await _cleanup_flood_tracker(force=True)
                except Exception:
                    pass
                try:
                    await _prune_perf_caches()
                except Exception:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("❌ periodic_cleanup: %s", e)


async def _prune_perf_caches() -> int:
    async with _prune_caches_lock:
        removed = 0
        now = time.monotonic()
        try:
            stale = [
                k for k, (_, ts) in _group_log_channel_cache.items()
                if now - ts > _GROUP_LOG_CHANNEL_CACHE_TTL * 5
            ]
            for k in stale:
                _group_log_channel_cache.pop(k, None)
            removed += len(stale)
        except Exception:
            pass
        try:
            stale = [
                k for k, (_, ts) in _sec_settings_local_cache.items()
                if now - ts > _SEC_SETTINGS_LOCAL_TTL * 5
            ]
            for k in stale:
                _sec_settings_local_cache.pop(k, None)
            removed += len(stale)
        except Exception:
            pass
        try:
            stale = [
                k for k, (_, ts) in _ars_local_cache.items()
                if now - ts > _ARS_LOCAL_TTL * 5
            ]
            for k in stale:
                _ars_local_cache.pop(k, None)
            removed += len(stale)
        except Exception:
            pass
        try:
            stale = [
                k for k, (_, ts) in _admin_check_cache.items()
                if now - ts > _ADMIN_CHECK_CACHE_TTL * 5
            ]
            for k in stale:
                _admin_check_cache.pop(k, None)
            removed += len(stale)
        except Exception:
            pass
        try:
            stale = [
                k for k, (_, ts) in _PENALTY_DURATION_OVERRIDE_CACHE.items()
                if now - ts > _PENALTY_DURATION_OVERRIDE_TTL * 5
            ]
            for k in stale:
                _PENALTY_DURATION_OVERRIDE_CACHE.pop(k, None)
            removed += len(stale)
        except Exception:
            pass
        try:
            stale = [
                k for k, (_, ts) in _TRANSLATION_CACHE.items()
                if now - ts > _TRANSLATION_CACHE_TTL * 5
            ]
            for k in stale:
                _TRANSLATION_CACHE.pop(k, None)
            removed += len(stale)
        except Exception:
            pass
        if removed > 0:
            logger.debug("🧹 _prune_perf_caches: حُذف %d إدخال", removed)
        return removed


async def _cleanup_delete_failure_counter():
    try:
        async with _delete_failure_counter_lock:
            now = time.monotonic()
            stale = [
                k for k, (_, ts) in _delete_failure_counter.items()
                if now - ts > _DELETE_FAILURE_NOTIFY_WINDOW * 5
            ]
            for k in stale:
                _delete_failure_counter.pop(k, None)
    except Exception:
        pass
    try:
        async with _delete_failure_notify_lock:
            now = time.monotonic()
            stale = [
                k for k, ts in _delete_failure_notified.items()
                if now - ts > _DELETE_FAILURE_NOTIFY_COOLDOWN * 2
            ]
            for k in stale:
                _delete_failure_notified.pop(k, None)
    except Exception:
        pass


async def _acquire_group_limiter(chat_id):
    try:
        limiter = await GroupRateLimiterManager.get(chat_id)
        await limiter.acquire()
        return limiter, True
    except Exception as e:
        logger.warning("⚠️ group limiter acquire: %s", e)
        return None, False


async def _release_group_limiter(limiter, acquired):
    if not limiter or not acquired:
        return
    try:
        release = getattr(limiter, 'release', None)
        if callable(release):
            result = release()
            if asyncio.iscoroutine(result):
                await result
    except Exception:
        pass


async def _trans(key, lang, default=""):
    if not key:
        return default or ""
    try:
        if lang and lang != 'off':
            text = TranslationManager.get_text(lang, key)
            if text and text != key:
                return text
    except Exception:
        pass
    try:
        if lang and lang != 'off':
            text = await get_text(lang, key)
            if text and text != key:
                return text
    except Exception:
        pass
    return default or key


def _fmt(template, **kwargs) -> str:
    try:
        return template.format(**kwargs)
    except (KeyError, IndexError):
        return template


async def _ensure_lang(update, context) -> str:
    lang = context.user_data.get('lang')
    if lang:
        return lang
    try:
        user_id = (
            update.effective_user.id
            if update and update.effective_user else None)
    except Exception:
        user_id = None
    if user_id:
        try:
            from cache import user_cache
            cached = await user_cache.get(user_id)
            if cached and cached.get('language'):
                lang = cached['language']
                context.user_data['lang'] = lang
                return lang
        except Exception:
            pass
        try:
            lang = await asyncio.wait_for(
                DB.get_user_language(user_id), timeout=2.0) or 'ar'
            context.user_data['lang'] = lang
            return lang
        except Exception:
            pass
    return 'ar'


def clear_lang_cache(context):
    try:
        context.user_data.pop('lang', None)
        context.user_data.pop('translation_cache', None)
        context.user_data.pop('cached_translations', None)
        context.user_data.pop('last_translation', None)
    except Exception:
        pass


async def get_security_settings_cached(chat_id) -> dict:
    now = time.monotonic()
    try:
        entry = _sec_settings_local_cache.get(int(chat_id))
    except (TypeError, ValueError):
        entry = None
    if entry is not None:
        cached_value, cached_at = entry
        if now - cached_at < _SEC_SETTINGS_LOCAL_TTL:
            return cached_value
    settings = None
    try:
        settings = await settings_cache.get_security(chat_id)
    except Exception as e:
        logger.debug("settings_cache.get_security(%s): %s", chat_id, e)
    if settings is None or not isinstance(settings, dict):
        db_error = None
        try:
            settings = await DB.get_security_settings(chat_id)
        except Exception as e:
            db_error = e
            logger.debug("DB.get_security_settings(%s): %s", chat_id, e)
            settings = None
        if settings is None and db_error is not None:
            # Never turn a transient database outage into "all protections
            # disabled". Reuse a recent last-known-good value when available;
            # otherwise fail the handler so the durable inbox can retry.
            if entry is not None:
                cached_value, cached_at = entry
                stale_age = max(0.0, now - cached_at)
                if stale_age <= (_SEC_SETTINGS_LOCAL_TTL * 5):
                    logger.warning(
                        "get_security_settings_cached(%s): DB unavailable; "
                        "using last-known-good settings (age=%.1fs)",
                        chat_id, stale_age,
                    )
                    return cached_value
            logger.error(
                "get_security_settings_cached(%s): DB unavailable and no "
                "recent last-known-good settings; propagating failure",
                chat_id,
            )
            raise RuntimeError(
                f"Security settings unavailable for chat {chat_id}"
            ) from db_error
        if settings is None:
            # A missing row is a valid empty configuration; DB access itself
            # succeeded, so normal defaults may be applied and cached.
            settings = {}
        settings = _row_to_dict_local(settings) or {}
        try:
            await settings_cache.set_security(chat_id, settings)
        except Exception:
            pass
    if len(_sec_settings_local_cache) >= _SEC_SETTINGS_LOCAL_MAX:
        try:
            oldest = sorted(
                _sec_settings_local_cache.items(),
                key=lambda kv: kv[1][1],
            )[: max(1, _SEC_SETTINGS_LOCAL_MAX // 5)]
            for k, _ in oldest:
                _sec_settings_local_cache.pop(k, None)
        except Exception:
            pass
    try:
        _sec_settings_local_cache[int(chat_id)] = (settings, now)
    except (TypeError, ValueError):
        pass
    return settings


async def _get_batched_message_settings(
    chat_id: int,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    now = time.monotonic()
    try:
        chat_id_int = int(chat_id)
    except (TypeError, ValueError):
        return {}, {}

    sec_entry = _sec_settings_local_cache.get(chat_id_int)
    sec_ready = (
        sec_entry is not None
        and (now - sec_entry[1]) < _SEC_SETTINGS_LOCAL_TTL
    )

    ars_ready_local = False
    ars_cached = None
    ars_local_entry = _ars_local_cache.get(chat_id_int)
    if ars_local_entry is not None:
        if (now - ars_local_entry[1]) < _ARS_LOCAL_TTL:
            ars_ready_local = True

    ars_ready_smart = False
    if sec_ready:
        try:
            ars_cached = await settings_cache.get_auto_reply_settings(
                chat_id_int)
        except Exception:
            ars_cached = None
        ars_ready_smart = isinstance(ars_cached, dict)

    def _pick_ars():
        if ars_ready_local:
            return ars_local_entry[0]
        return ars_cached

    if sec_ready and (ars_ready_smart or ars_ready_local):
        return sec_entry[0], _pick_ars()

    if not sec_ready and (ars_ready_smart or ars_ready_local):
        try:
            sec_data = await get_security_settings_cached(chat_id_int)
            logger.info(
                "⚡ PARTIAL-SETTINGS hit (sec-only) | chat=%s | "
                "sec_keys=%d ars_source=%s",
                chat_id_int, len(sec_data),
                "local" if ars_ready_local else "smart")
            return sec_data, _pick_ars()
        except Exception as _pe:
            logger.warning(
                "POLISH-13 partial_return failed: %s — "
                "falling back to full BATCH path",
                _pe)

    if _db_is_pg():
        try:
            row = await asyncio.wait_for(DB.fetchone(
                """
                SELECT
                  (SELECT to_jsonb(s) FROM group_security s
                    WHERE chat_id = $1) AS sec,
                  (SELECT to_jsonb(a) FROM auto_reply_settings a
                    WHERE chat_id = $1) AS ars,
                  EXISTS(SELECT 1 FROM group_security
                          WHERE chat_id = $1) AS sec_exists,
                  EXISTS(SELECT 1 FROM auto_reply_settings
                          WHERE chat_id = $1) AS ars_exists
                """,
                (chat_id_int,),
            ), timeout=3.0)
            rd = _row_to_dict_local(row) or {}

            sec_data: Dict[str, Any] = {}
            ars_data: Dict[str, Any] = {}
            sec_exists = bool(rd.get("sec_exists"))
            ars_exists = bool(rd.get("ars_exists"))

            _sec_raw = rd.get("sec")
            if isinstance(_sec_raw, dict):
                sec_data = _sec_raw
            elif isinstance(_sec_raw, str) and _sec_raw:
                try:
                    parsed = json.loads(_sec_raw)
                    if isinstance(parsed, dict):
                        sec_data = parsed
                except Exception as _je:
                    logger.debug(
                        "BATCH-SETTINGS: sec JSON parse: %s", _je)

            _ars_raw = rd.get("ars")
            if isinstance(_ars_raw, dict):
                ars_data = _ars_raw
            elif isinstance(_ars_raw, str) and _ars_raw:
                try:
                    parsed = json.loads(_ars_raw)
                    if isinstance(parsed, dict):
                        ars_data = parsed
                except Exception as _je:
                    logger.debug(
                        "BATCH-SETTINGS: ars JSON parse: %s", _je)

            if isinstance(sec_data, dict):
                try:
                    if (len(_sec_settings_local_cache)
                            >= _SEC_SETTINGS_LOCAL_MAX):
                        oldest = sorted(
                            _sec_settings_local_cache.items(),
                            key=lambda kv: kv[1][1],
                        )[: max(1, _SEC_SETTINGS_LOCAL_MAX // 5)]
                        for k, _ in oldest:
                            _sec_settings_local_cache.pop(k, None)
                    _sec_settings_local_cache[chat_id_int] = (
                        sec_data, now)
                except Exception:
                    pass

            if isinstance(ars_data, dict):
                try:
                    if len(_ars_local_cache) >= _ARS_LOCAL_MAX:
                        oldest = sorted(
                            _ars_local_cache.items(),
                            key=lambda kv: kv[1][1],
                        )[: max(1, _ARS_LOCAL_MAX // 5)]
                        for k, _ in oldest:
                            _ars_local_cache.pop(k, None)
                    _ars_local_cache[chat_id_int] = (ars_data, now)
                except Exception:
                    pass

            gather_coros = []
            if sec_exists and isinstance(sec_data, dict):
                gather_coros.append(
                    settings_cache.set_security(chat_id_int, sec_data))
            if ars_exists and isinstance(ars_data, dict):
                gather_coros.append(
                    settings_cache.set_auto_reply_settings(
                        chat_id_int, ars_data))
            if gather_coros:
                try:
                    await asyncio.gather(
                        *gather_coros, return_exceptions=True)
                except Exception:
                    pass

            logger.info(
                "⚡ BATCH-SETTINGS hit (PG, 1 RTT) | chat=%s | "
                "sec_exists=%s ars_exists=%s sec_keys=%d ars_keys=%d",
                chat_id_int, sec_exists, ars_exists,
                len(sec_data), len(ars_data))
            return sec_data, ars_data

        except Exception as e:
            logger.debug(
                "BATCH-SETTINGS PG failed: %s — "
                "fallback to 2 queries", e)

    sec_data = await get_security_settings_cached(chat_id_int)
    try:
        ars_data = await get_auto_reply_settings_cached(chat_id_int)
    except Exception:
        ars_data = {}
    return sec_data, ars_data


async def get_auto_reply_settings_cached(chat_id) -> dict:
    now = time.monotonic()
    try:
        chat_id_int = int(chat_id)
    except (TypeError, ValueError):
        chat_id_int = None

    if chat_id_int is not None:
        entry = _ars_local_cache.get(chat_id_int)
        if entry is not None and (now - entry[1]) < _ARS_LOCAL_TTL:
            return entry[0]

    cached = await settings_cache.get_auto_reply_settings(chat_id)
    if cached is not None and isinstance(cached, dict):
        if chat_id_int is not None:
            try:
                _ars_local_cache[chat_id_int] = (cached, now)
            except Exception:
                pass
        return cached

    settings = await DB.get_auto_reply_settings(chat_id)
    settings = _row_to_dict_local(settings) or {}
    try:
        await settings_cache.set_auto_reply_settings(chat_id, settings)
    except Exception:
        pass
    if chat_id_int is not None:
        try:
            if len(_ars_local_cache) >= _ARS_LOCAL_MAX:
                oldest = sorted(
                    _ars_local_cache.items(),
                    key=lambda kv: kv[1][1],
                )[: max(1, _ARS_LOCAL_MAX // 5)]
                for k, _ in oldest:
                    _ars_local_cache.pop(k, None)
            _ars_local_cache[chat_id_int] = (settings, now)
        except Exception:
            pass
    return settings


async def invalidate_security_cache(chat_id=None):
    await settings_cache.invalidate_security(chat_id)
    _invalidate_sec_settings_local(chat_id)
    _invalidate_penalty_duration_override_cache()


async def invalidate_auto_reply_cache(chat_id=None):
    await settings_cache.invalidate_auto_reply(chat_id)
    try:
        if chat_id is None or int(chat_id) == -1:
            _ars_local_cache.clear()
        else:
            _ars_local_cache.pop(int(chat_id), None)
    except Exception:
        pass


# ═════════════════════════════════════════════════════════════════════
# v7.18.49 FIX-TRANSLATE-BLOCKING
# v7.18.55 FIX-TRANSLATE-ASYNC-SAFE
# ═════════════════════════════════════════════════════════════════════

async def _translate_safe(text: str, lang: str) -> Optional[str]:
    """v7.18.49: wraps TranslationManager.translate() — async safe + cache."""
    if not text or not lang or lang == 'off':
        return None

    now = time.monotonic()
    cache_key = (text[:200], lang)
    entry = _TRANSLATION_CACHE.get(cache_key)
    if entry is not None:
        cached_text, cached_at = entry
        if now - cached_at < _TRANSLATION_CACHE_TTL:
            return cached_text

    try:
        _translate_fn = TranslationManager.translate
        _is_async_translate = inspect.iscoroutinefunction(_translate_fn)

        if _is_async_translate:
            translated = await asyncio.wait_for(
                _translate_fn(text, lang),
                timeout=_TRANSLATION_TIMEOUT_SEC,
            )
        else:
            translated = await asyncio.wait_for(
                asyncio.to_thread(_translate_fn, text, lang),
                timeout=_TRANSLATION_TIMEOUT_SEC,
            )
    except asyncio.TimeoutError:
        logger.warning(
            "⏱️ TRANSLATE-TIMEOUT | lang=%s len=%d >%.1fs",
            lang, len(text), _TRANSLATION_TIMEOUT_SEC)
        return None
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.debug("_translate_safe: %s", e)
        return None

    if translated and translated != text:
        if len(_TRANSLATION_CACHE) >= _TRANSLATION_CACHE_MAX:
            try:
                oldest = sorted(
                    _TRANSLATION_CACHE.items(),
                    key=lambda kv: kv[1][1],
                )[:max(1, _TRANSLATION_CACHE_MAX // 4)]
                for k, _ in oldest:
                    _TRANSLATION_CACHE.pop(k, None)
            except Exception:
                pass
        _TRANSLATION_CACHE[cache_key] = (translated, now)
        return translated

    return None


async def _detect_and_translate(update, context, chat_id, user_id, text):
    if not text or len(text.strip()) < TRANSLATION_MIN_TEXT_LENGTH:
        return None
    if len(text.strip()) > TRANSLATION_MAX_TEXT_LENGTH:
        return None
    try:
        lang = await _ensure_lang(update, context)
        if not lang or lang == 'off':
            return None
        if text.startswith('/'):
            return None
        stripped = text.strip()
        if stripped.startswith(('http://', 'https://', 'www.')):
            return None
        is_arabic = TranslationManager.detect_arabic(text)
        if lang == 'ar' and is_arabic:
            return None
        if lang != 'ar' and not is_arabic:
            return None

        translated = await _translate_safe(text, lang)

        if translated and translated != text:
            return translated
    except Exception:
        pass
    return None


async def _send_translation_reply(
    bot, chat_id, original_message_id, translated, lang, context=None,
):
    if not translated:
        return
    try:
        label = (
            TranslationManager.get_text(lang, "translation_label")
            or "🌐 <b>Translation:</b>")
    except Exception:
        label = "🌐 <b>Translation:</b>"
    try:
        translated_safe = escape(str(translated))
        kwargs = {
            "chat_id": chat_id,
            "text": f"{label}\n{translated_safe}",
            "parse_mode": "HTML",
        }
        if original_message_id:
            kwargs["reply_to_message_id"] = original_message_id
        sent = await bot.send_message(**kwargs)
        if sent and getattr(sent, 'message_id', None):
            _spawn_delete_after_delay(
                bot, chat_id, sent.message_id,
                TRANSLATION_REPLY_DELETE_DELAY, context=context)
    except Exception:
        pass


async def _get_mute_expiry_snapshot(bot, chat_id, user_id):
    """Return the known pre-request mute expiry, 0 if not muted, or None if unknown."""
    get_member = getattr(bot, "get_chat_member", None)
    if not callable(get_member):
        return None
    member = await get_member(chat_id=chat_id, user_id=user_id)
    status = str(getattr(member, "status", "")).lower()
    if status == "restricted":
        if getattr(member, "is_member", None) is not True:
            return None
        if getattr(member, "can_send_messages", None) is not False:
            return 0.0
        until_date = getattr(member, "until_date", None)
        to_timestamp = getattr(until_date, "timestamp", None)
        if not callable(to_timestamp):
            return None
        try:
            return float(to_timestamp())
        except (TypeError, ValueError, OverflowError, OSError):
            return None
    if status in {"member", "administrator", "creator"}:
        return 0.0
    return None


async def _verify_ambiguous_mute_outcome(
    bot, chat_id, user_id, duration_seconds, requested_at=None,
    baseline_expiry=None,
) -> bool:
    """Confirm only a newly-applied mute; never retries the penalty."""
    try:
        duration = float(duration_seconds)
        baseline = float(baseline_expiry)
    except (TypeError, ValueError, OverflowError):
        return False
    if duration <= 0:
        return False

    get_member = getattr(bot, "get_chat_member", None)
    if not callable(get_member):
        return False

    member = await get_member(chat_id=chat_id, user_id=user_id)
    if str(getattr(member, "status", "")).lower() != "restricted":
        return False
    if getattr(member, "is_member", None) is not True:
        return False
    if getattr(member, "can_send_messages", None) is not False:
        return False

    until_date = getattr(member, "until_date", None)
    to_timestamp = getattr(until_date, "timestamp", None)
    if not callable(to_timestamp):
        return False
    try:
        expires_at = float(to_timestamp())
    except (TypeError, ValueError, OverflowError, OSError):
        return False

    try:
        request_started_at = (
            float(requested_at) if requested_at is not None else time.time()
        )
    except (TypeError, ValueError, OverflowError):
        return False
    tolerance = min(30.0, max(5.0, duration * 0.01))
    # The expiry must both cover this request's duration and be later than
    # the pre-request expiry. An already-active mute is not evidence.
    return (
        expires_at >= request_started_at + duration - tolerance
        and expires_at > baseline + 1.0
    )


async def apply_violation_penalty(
    update, context, chat_id, user_id,
    violation_type, penalty_type, duration_seconds, lang='ar',
):
    try:
        username = ""
        first_name = ""
        chat_name = ""
        try:
            if update and update.effective_user:
                username = update.effective_user.username or ""
                first_name = update.effective_user.first_name or ""
            if update and update.effective_chat:
                chat_name = update.effective_chat.title or ""
        except Exception:
            pass
        return await apply_penalty(
            context.bot, chat_id, user_id, penalty_type, duration_seconds,
            f"violation: {violation_type}",
            moderator=context.bot.id,
            username=username, first_name=first_name, chat_name=chat_name,
            lang=lang, raise_on_outcome=True)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        from utils import PenaltyOutcomeUnknown, PenaltyRejected
        if isinstance(e, (PenaltyOutcomeUnknown, PenaltyRejected)):
            raise
        logger.error("❌ apply_violation_penalty: %s", e, exc_info=True)
        raise PenaltyOutcomeUnknown(
            f"automatic penalty outcome unknown: {str(e)[:100]}") from e


_BLOCKED_HOST_PATTERNS = (
    "localhost", "127.", "0.0.0.0", "::1",
    "10.", "192.168.", "169.254.", "metadata.google",
)


def _is_safe_url(url) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").lower()
        if not host:
            return False
        if any(ord(c) > 127 for c in host):
            return False
        try:
            ip = ipaddress.ip_address(host)
            if (ip.is_private or ip.is_loopback or ip.is_reserved
                    or ip.is_link_local or ip.is_multicast):
                return False
        except ValueError:
            pass
        for pattern in _BLOCKED_HOST_PATTERNS:
            if host.startswith(pattern) or host == pattern.rstrip("."):
                return False
        return True
    except Exception:
        return False


def _parse_contest_date(date_str):
    if not date_str:
        return None
    date_str = date_str.strip()
    if date_str.endswith(("Z", "z")):
        date_str = date_str[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(date_str)
    except (ValueError, TypeError):
        pass
    try:
        return datetime.fromisoformat(date_str.replace(" ", "T"))
    except (ValueError, TypeError):
        pass
    for fmt in (
        "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d", "%d-%m-%Y %H:%M", "%d-%m-%Y",
    ):
        try:
            return datetime.strptime(date_str, fmt)
        except (ValueError, TypeError):
            continue
    return None


def _parse_channel_ref(raw: str) -> Tuple[bool, str]:
    """v7.18.43 FIX-WWW-TME + v7.18.44 FIX-WWW-CASE."""
    if not raw:
        return False, "empty"
    s = raw.strip()
    if not s:
        return False, "empty"
    if s.startswith('@'):
        username = s[1:]
        if re.match(r'^[a-zA-Z][a-zA-Z0-9_]{3,31}$', username):
            return True, ""
        return False, "invalid_username"
    if s.lstrip('-').isdigit():
        try:
            cid = int(s)
            if cid != 0:
                return True, ""
        except (ValueError, TypeError):
            pass
        return False, "invalid_id"
    try:
        parsed = urlparse(s)
        netloc = (parsed.netloc or "").lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        if (parsed.scheme in ('http', 'https')
                and netloc in (
                    't.me', 'telegram.me', 'telegram.dog')):
            path = parsed.path.lstrip('/')
            if path:
                return True, ""
            return False, "empty_path"
    except Exception:
        pass
    s_lower = s.lower()
    if s_lower.startswith((
        't.me/', 'www.t.me/',
        'telegram.me/', 'www.telegram.me/',
        'telegram.dog/', 'www.telegram.dog/',
    )):
        return True, ""
    if re.match(r'^[a-zA-Z][a-zA-Z0-9_]{3,31}$', s):
        return True, ""
    return False, "unknown_format"


_SCHEMELESS_TG_HOSTS_RE = re.compile(
    r'^(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/',
    re.IGNORECASE,
)


def _extract_username_from_schemeless_url(raw: str) -> Optional[str]:
    """v7.18.46: يستخرج username من روابط Telegram بدون scheme."""
    if not raw:
        return None
    s = raw.strip()
    if not _SCHEMELESS_TG_HOSTS_RE.match(s):
        return None
    path = _SCHEMELESS_TG_HOSTS_RE.sub('', s, count=1)
    path = re.split(r'[/?#]', path, maxsplit=1)[0]
    if not path:
        return None
    if path.startswith(('+', 'joinchat')):
        return None
    if not re.match(r'^[a-zA-Z][a-zA-Z0-9_]{3,31}$', path):
        return None
    return path


async def _check_admin_in_chat(context, chat_id, user_id) -> bool:
    if user_id == CONFIG.PRIMARY_OWNER_ID:
        return True
    try:
        cache_key = (int(chat_id), int(user_id))
    except (TypeError, ValueError):
        cache_key = None
    if cache_key is not None:
        now = time.monotonic()
        entry = _admin_check_cache.get(cache_key)
        if entry is not None:
            cached_value, cached_at = entry
            if now - cached_at < _ADMIN_CHECK_CACHE_TTL:
                return cached_value
    result = False
    try:
        if await is_authorized_in_group(context.bot, chat_id, user_id):
            result = True
    except Exception:
        pass
    if not result:
        try:
            if _db_is_pg():
                _admin_sql = (
                    "SELECT 1 FROM group_admins "
                    "WHERE chat_id = {} "
                    "AND user_id = {} LIMIT 1".format(_pg_ph(1), _pg_ph(2)))
            else:
                _admin_sql = (
                    "SELECT 1 FROM group_admins "
                    "WHERE chat_id = ? AND user_id = ? LIMIT 1")
            row = await DB.fetchval(_admin_sql, (chat_id, user_id))
            result = row is not None
        except Exception as _ae:
            logger.debug(
                "_check_admin_in_chat fetchval: %s", _ae)
            result = False
    if cache_key is not None:
        if len(_admin_check_cache) >= _ADMIN_CHECK_CACHE_MAX:
            try:
                oldest = sorted(
                    _admin_check_cache.items(),
                    key=lambda kv: kv[1][1],
                )[: max(1, _ADMIN_CHECK_CACHE_MAX // 5)]
                for k, _ in oldest:
                    _admin_check_cache.pop(k, None)
            except Exception:
                pass
        try:
            _admin_check_cache[cache_key] = (
                result, time.monotonic())
        except Exception:
            pass
    return result


async def _verify_bot_in_log_channel(context, channel_id):
    if not channel_id:
        return False, "invalid_channel_id"
    try:
        bot_id = context.bot.id
    except Exception:
        return False, "bot_id_unavailable"
    if not bot_id:
        return False, "bot_id_missing"

    last_reason = "unknown_error"
    for attempt in (1, 2):
        try:
            member = await asyncio.wait_for(
                context.bot.get_chat_member(channel_id, bot_id),
                timeout=10.0)
        except asyncio.TimeoutError:
            last_reason = "timeout"
            if attempt == 1:
                logger.debug(
                    "WAIT_LOG_CH verify: timeout — retrying (id=%s)",
                    channel_id)
                await asyncio.sleep(0.5)
                continue
            return False, "timeout"
        except (BadRequest, Forbidden) as e:
            err = str(e).lower()
            if any(x in err for x in (
                "chat not found", "bot is not a member",
                "member not found", "user not found",
                "bot was kicked", "bot was blocked",
            )):
                return False, "bot_not_member"
            if "chat_admin_required" in err or "not enough rights" in err:
                return False, "need_admin_rights"
            return False, "bad_request"
        except Exception as e:
            err_str = str(e).lower()
            transient = any(x in err_str for x in (
                "timeout", "connection", "network",
                "temporary", "server error", "502", "503", "504",
            ))
            if transient and attempt == 1:
                last_reason = f"net_{type(e).__name__}"
                logger.debug(
                    "WAIT_LOG_CH verify: transient network (%s) — "
                    "retrying (id=%s)", e, channel_id)
                await asyncio.sleep(1.0)
                continue
            last_reason = (
                f"net_{type(e).__name__}" if transient
                else "unknown_error")
            logger.warning(
                "_verify_bot_in_log_channel (attempt=%d): %s | reason=%s",
                attempt, e, last_reason)
            return False, last_reason

        status = getattr(member, "status", None)
        if status not in ("administrator", "creator"):
            return False, "not_admin"
        if getattr(member, "can_post_messages", None) is False:
            return False, "no_post_permission"
        return True, ""

    return False, last_reason


def _verify_bot_in_log_channel_error_text(reason) -> str:
    if reason and reason.startswith("net_"):
        return "❌ تعذّر الوصول للقناة (خطأ شبكة)."
    mapping = {
        "invalid_channel_id": "❌ معرّف القناة غير صالح.",
        "timeout": "⏱️ انتهت مهلة الاتصال.",
        "bot_not_member": "❌ البوت ليس عضواً في القناة.",
        "need_admin_rights": "❌ البوت يحتاج صلاحيات مشرف.",
        "not_admin": "❌ البوت ليس مشرفاً.",
        "no_post_permission": "❌ البوت لا يملك صلاحية النشر.",
        "bad_request": "❌ تعذّر الوصول للقناة.",
        "bot_id_unavailable": "❌ تعذّر قراءة معرّف البوت.",
        "bot_id_missing": "❌ معرّف البوت فارغ.",
        "unknown_error": "❌ تعذّر التحقق من قناة السجل.",
    }
    return mapping.get(reason, "❌ تعذّر التحقق من قناة السجل.")


try:
    from database_settings import _is_valid_channel_ref  # noqa: F401
except ImportError:
    _TG_USERNAME_RE_FALLBACK = re.compile(
        r'^[a-zA-Z][a-zA-Z0-9_]{3,31}$')

    def _is_valid_channel_ref(value):
        if value is None:
            return True
        value_str = str(value).strip()
        if not value_str:
            return True
        if value_str.lstrip('-').isdigit():
            return True
        if value_str.startswith('@'):
            return bool(
                _TG_USERNAME_RE_FALLBACK.match(value_str[1:]))
        if _TG_USERNAME_RE_FALLBACK.match(value_str):
            return True
        return False


_compiled_banned_patterns: "OrderedDict[str, re.Pattern]" = OrderedDict()
_compiled_spaced_patterns: "OrderedDict[str, re.Pattern]" = OrderedDict()

_WORD_SEP_CLASS = r'[\s\-_.|/*+=~^´`°·،؛•●○◦▪▫■□♦♢※]'


def _bwm_is_word_char(ch: str) -> bool:
    """Match Python regex \\w semantics for all banned-word matcher paths."""
    return bool(ch) and (ch.isalnum() or ch == "_")


def _get_banned_pattern(banned_word: str) -> Optional[re.Pattern]:
    cached = _compiled_banned_patterns.get(banned_word)
    if cached is not None:
        _compiled_banned_patterns.move_to_end(banned_word)
        return cached
    try:
        escaped = re.escape(banned_word).replace(r'\ ', r'\s+')
        pattern = re.compile(
            rf'(?<!\w){escaped}(?!\w)', re.IGNORECASE | re.UNICODE)
    except Exception:
        return None
    _compiled_banned_patterns[banned_word] = pattern
    if len(_compiled_banned_patterns) > MAX_COMPILED_BANNED_PATTERNS:
        _compiled_banned_patterns.popitem(last=False)
    return pattern


def _get_spaced_banned_pattern(banned_word: str) -> Optional[re.Pattern]:
    cached = _compiled_spaced_patterns.get(banned_word)
    if cached is not None:
        _compiled_spaced_patterns.move_to_end(banned_word)
        return cached
    try:
        if len(banned_word) < 3 or len(banned_word) > 15:
            return None
        chars = list(banned_word)
        body = r'[\s\-_.|/*+=~^`•●○▪▫■□♦♢※]{1,2}'.join(
            re.escape(c) for c in chars)
        pattern = re.compile(
            rf'(?<!\w){body}(?!\w)', re.IGNORECASE | re.UNICODE)
    except Exception:
        return None
    _compiled_spaced_patterns[banned_word] = pattern
    if len(_compiled_spaced_patterns) > MAX_COMPILED_BANNED_PATTERNS:
        _compiled_spaced_patterns.popitem(last=False)
    return pattern


def _contains_banned_word(text, banned_word) -> bool:
    if not text or not banned_word:
        return False
    if len(text) > 4000:
        text = text[:4000]
    try:
        if _HAS_BWM and _bwm_contains is not None:
            return _bwm_contains(text, banned_word)
        normalized_text = _normalize_text(text).lower()
        normalized_word = _normalize_text(str(banned_word)).lower()
        # Keep the legacy fallback's Arabic normalization aligned with the
        # primary BWM matcher (hamza/alif variants, taa marbuta, yaa, and tatweel).
        normalized_text = normalized_text.replace(_BWM_TATWEEL, '').translate(_BWM_UNIFY_TABLE)
        normalized_word = normalized_word.replace(_BWM_TATWEEL, '').translate(_BWM_UNIFY_TABLE)
        if not normalized_word:
            return False
        pattern = _get_banned_pattern(normalized_word)
        if pattern is not None and pattern.search(normalized_text):
            return True
        if ANTIEVASION_COMPACT_WORDS and len(normalized_word) >= 3:
            # Keep compact matching aligned with the primary matcher: retain
            # source positions so a hit inside a longer token is not blocked.
            compact_parts = []
            compact_map = []
            for _ci, _ch in enumerate(normalized_text):
                if re.fullmatch(_WORD_SEP_CLASS, _ch):
                    continue
                compact_parts.append(_ch)
                compact_map.append(_ci)
            compact_text = ''.join(compact_parts)
            compact_word = re.sub(_WORD_SEP_CLASS, '', normalized_word)
            if compact_word and len(compact_word) >= 3:
                idx = 0
                while True:
                    pos = compact_text.find(compact_word, idx)
                    if pos < 0:
                        break
                    end = pos + len(compact_word)
                    orig_start = compact_map[pos]
                    orig_end = compact_map[end - 1] + 1
                    left_ok = (
                        orig_start == 0
                        or not _bwm_is_word_char(normalized_text[orig_start - 1])
                    )
                    right_ok = (
                        orig_end >= len(normalized_text)
                        or not _bwm_is_word_char(normalized_text[orig_end])
                    )
                    if left_ok and right_ok:
                        return True
                    idx = pos + 1
            spaced_pattern = _get_spaced_banned_pattern(normalized_word)
            if spaced_pattern is not None and spaced_pattern.search(normalized_text):
                return True
        return False
    except Exception:
        try:
            return (
                str(banned_word).strip().lower()
                == str(text).strip().lower())
        except Exception:
            return False


def _accepts_state_arg(handler, handler_name: str) -> bool:
    with _private_sig_cache_lock:
        cached = _private_handler_signature_cache.get(handler_name)
    if cached is not None:
        return cached
    try:
        sig = inspect.signature(handler)
        params = [
            p for p in sig.parameters.values()
            if p.kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        result = len(params) >= 3
    except (TypeError, ValueError):
        result = False
    with _private_sig_cache_lock:
        if len(_private_handler_signature_cache) >= _PRIVATE_SIG_CACHE_MAX:
            try:
                _private_handler_signature_cache.pop(
                    next(iter(_private_handler_signature_cache)))
            except (StopIteration, KeyError):
                pass
        _private_handler_signature_cache[handler_name] = result
    return result


_EXTERNAL_HANDLED_STATES = frozenset({
    "WAIT_UPDATE_CH",
    "WAIT_UPDATE_CHANNEL",
    "WAIT_IMPORT_FILE",
    "WAIT_BACKUP_FILE",
})


# ═════════════════════════════════════════════════════════════════════
# v7.18.62 FIX-BWM-SUBSTRING: substring matching (بدل 1888 regex)

# ═════════════════════════════════════════════════════════════════
# v7.18.63 FIX-BWM-ANTIEVASION: سد تجاوزات فلتر الكلمات
# ═════════════════════════════════════════════════════════════════
# التطويل U+0640 يُزال من النص (كان يُزال من الكلمة فقط) +
# مسار compact للمسافات/الفواصل بين الحروف (بخريطة مواضع تُفحص
# عليها حدود الكلمة) + توحيد الحروف العربية (أ/إ/آ→ا، ة→ه،
# ى→ي) على النص والكلمة + عتبة compact (>= 3 حروف مدمجة).
# ---------------------------------------------------------------------

_BWM_ARABIC_UNIFY = {
    'أ': 'ا', 'إ': 'ا', 'آ': 'ا', 'ٱ': 'ا',
    'ة': 'ه', 'ى': 'ي', 'ؤ': 'و', 'ئ': 'ي',
}
_BWM_UNIFY_TABLE = str.maketrans(_BWM_ARABIC_UNIFY)

# حرف التطويل U+0640 (بُني بـ chr — لا شرطة مائلة في المصدر)
_BWM_TATWEEL = chr(0x0640)

# فواصل بين الحروف: مسافة + TAB/LF/VT/FF/CR + رموز شائعة
_BWM_SEP_CHARS = (
    chr(32) + chr(9) + chr(10) + chr(11) + chr(12) + chr(13)
    + '-_.|/*+=~^' + chr(96) + chr(0x00B4)
    + '°·،؛•●○◦▪▫■□♦♢※'
)
_BWM_SEP_RE = re.compile('[' + re.escape(_BWM_SEP_CHARS) + ']+')
_BWM_SEP_SET = set(_BWM_SEP_CHARS)

# cache لأشكال الكلمات (unified, compact) — يُحسب مرة واحدة لكل كلمة
_BWM_WORD_FORMS_CACHE: dict = {}
_BWM_WORD_FORMS_MAX: int = 10000


def _bwm_word_forms(word: str) -> Tuple[str, str]:
    # (unified, compact) للكلمة — بعد إزالة التطويل + التوحيد + الفواصل
    forms = _BWM_WORD_FORMS_CACHE.get(word)
    if forms is not None:
        return forms
    unified = word.replace(_BWM_TATWEEL, '')
    unified = unified.translate(_BWM_UNIFY_TABLE)
    compact = _BWM_SEP_RE.sub('', unified)
    forms = (unified, compact)
    if len(_BWM_WORD_FORMS_CACHE) < _BWM_WORD_FORMS_MAX:
        _BWM_WORD_FORMS_CACHE[word] = forms
    return forms
# ═════════════════════════════════════════════════════════════════════
async def _bwm_check_nonblocking(
    text: str, chat_id: int,
) -> Optional[str]:
    """
    v7.18.62 FIX-BWM-SUBSTRING: مطابقة O(text + words) عبر substring.

    المشكلة (v7.18.61): 1888 × re.compile للأزواج العربية = ~5.6s على
    0.5 CPU + GC pressure → warmup timeout → BWM-MATCH-TIMEOUT 5s
    (شوهد على chat=-1003669001897: handle_group 9004ms).

    الحل: تجنّب regex تماماً. normalize(text) مرة واحدة، ثم substring
    check O(1) لكل كلمة، مع word-boundary يدوي (isalnum).
    زمن مطابقة 1888 كلمة على نص قصير = ~1-20ms.

    Trade-off: فقدان (?<!\\w)...(?!\\w) regex — لكن isalnum() اليدوي
    يُعطي نفس السلوك تقريباً (يدعم العربية واللاتينية والأرقام).
    """
    if not _HAS_BWM or _bwm_contains is None:
        return None

    # Phase 1: جلب الكلمات (main loop)
    banned_words: Optional[List[str]] = None
    try:
        banned_words = await asyncio.wait_for(
            get_banned_words_cached(chat_id, raise_on_error=True),
            timeout=1.5,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "⏱️ BWM-CACHE-TIMEOUT | chat=%s >1.5s — skip",
            chat_id)
        return None
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning(
            "BWM cache fetch failed (%s): %s",
            type(e).__name__, str(e)[:100])
        return None

    # An empty list is a successful check with no match. None is
    # reserved for an unavailable/failed check so the caller can fall back.
    if not banned_words:
        return ""

    # Phase 2: substring matching في executor (سريع جداً)
    loop = asyncio.get_running_loop()
    executor = _get_bwm_executor()

    _words = list(banned_words)
    _text = text
    _normalize = _normalize_text

    def _run_match() -> Optional[str]:
        try:
            try:
                normalized_text = _normalize(_text).lower()
            except Exception:
                normalized_text = _text.lower()

            if not normalized_text:
                return ""

            # v7.18.63 ANTIEVASION: توحيد الحروف العربية + إزالة
            # التطويل من النص، ثم نسخة compact بلا فواصل (س ب ا م)
            # مع خريطة مواضع: فحص حدود الكلمة على النص الأصلي (الموحد)
            # لا على النص المدمج — يمنع false positives مثل كلمة داخل
            # كلمة أصلية، ويسمح بالتقاط "س ب ا م واضح".
            unified_text = normalized_text.replace(_BWM_TATWEEL, '')
            unified_text = unified_text.translate(_BWM_UNIFY_TABLE)
            compact_parts = []
            compact_map = []
            for _ci, _ch in enumerate(unified_text):
                if _ch in _BWM_SEP_SET:
                    continue
                compact_parts.append(_ch)
                compact_map.append(_ci)
            compact_text = ''.join(compact_parts)
            unified_len = len(unified_text)

            for bw in _words:
                if not bw:
                    continue
                bw_unified, bw_compact = _bwm_word_forms(bw)
                if not bw_unified:
                    continue

                # 1) مطابقة مباشرة على النص الموحد + حدود الكلمة
                idx = 0
                bw_len = len(bw_unified)
                text_len = len(unified_text)
                while True:
                    pos = unified_text.find(bw_unified, idx)
                    if pos < 0:
                        break
                    end = pos + bw_len
                    left_ok = (
                        pos == 0
                        or not _bwm_is_word_char(unified_text[pos - 1]))
                    right_ok = (
                        end >= text_len
                        or not _bwm_is_word_char(unified_text[end]))
                    if left_ok and right_ok:
                        return bw
                    idx = pos + 1

                # 2) v7.18.63 ANTIEVASION: مطابقة compact للكلمة
                #    المفصولة حروفًا (س ب ا م / س-ب-ا-م) — الحدود
                #    تُفحص على النص الأصلي عبر الخريطة + عتبة >= 3
                #    حروف مدمجة (تمنع false positives للكلمات القصيرة).
                if bw_compact and len(bw_compact) >= 3:
                    idx = 0
                    bw_len = len(bw_compact)
                    text_len = len(compact_text)
                    while True:
                        pos = compact_text.find(bw_compact, idx)
                        if pos < 0:
                            break
                        end = pos + bw_len
                        orig_start = compact_map[pos]
                        orig_end = compact_map[end - 1] + 1
                        left_ok = (
                            orig_start == 0
                            or not _bwm_is_word_char(unified_text[orig_start - 1]))
                        right_ok = (
                            orig_end >= unified_len
                            or not _bwm_is_word_char(unified_text[orig_end]))
                        if left_ok and right_ok:
                            return bw
                        idx = pos + 1

            # A completed full scan with no hit is distinct from a
            # matcher exception (which remains None and triggers fallback).
            return ""
        except Exception as e:
            logger.debug("BWM match error: %s", e)
            return None

    try:
        return await asyncio.wait_for(
            loop.run_in_executor(executor, _run_match),
            timeout=2.0,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "⏱️ BWM-MATCH-TIMEOUT | chat=%s >2.0s | words=%d",
            chat_id, len(_words))
        return None
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning(
            "BWM match executor error: %s: %s",
            type(e).__name__, str(e)[:100])
        return None


# ═════════════════════════════════════════════════════════════════════
# v7.18.53 FIX-LITE-FALLBACK: سياق مصغّر
# ═════════════════════════════════════════════════════════════════════
def _resolve_forwarded_or_button_violation(
    *, delete_forwarded, is_forwarded, is_auto_forwarded,
    is_protected_forward, is_protected_any_forward,
    button_links_enabled, has_button_link,
):
    """Choose the most specific configured violation before generic button links.

    A forwarded channel post can contain inline keyboard URLs. When both
    protections are enabled, classify it as forwarded so the forwarded
    violation's configured penalty is used consistently.
    """
    if delete_forwarded and (
        is_forwarded or is_auto_forwarded
        or is_protected_forward or is_protected_any_forward
    ):
        return "forwarded"
    if button_links_enabled and has_button_link:
        return "button_link"
    return None


def _resolve_primary_moderation_violation(
    *,
    delete_forwarded,
    is_forwarded,
    is_auto_forwarded,
    is_protected_forward,
    is_protected_any_forward,
    button_links_enabled,
    has_button_link,
    postbot_hard_block,
):
    """Preserve forwarded > button-link > hard-block moderation priority."""
    forwarded_or_button = _resolve_forwarded_or_button_violation(
        delete_forwarded=delete_forwarded,
        is_forwarded=is_forwarded,
        is_auto_forwarded=is_auto_forwarded,
        is_protected_forward=is_protected_forward,
        is_protected_any_forward=is_protected_any_forward,
        button_links_enabled=button_links_enabled,
        has_button_link=has_button_link,
    )
    if forwarded_or_button is not None:
        return forwarded_or_button
    if postbot_hard_block:
        return "postbot_pattern"
    return None


def _build_lite_context(message) -> Any:
    try:
        text = (
            getattr(message, "text", None)
            or getattr(message, "caption", None)
            or ""
        )
        if not isinstance(text, str):
            text = str(text) if text else ""
        text_limited = text[:2000]

        ctx = _MessageContext.from_text(text_limited)

        try:
            (
                _btn_count, _btn_urls, _btn_texts, _btn_urls_raw,
            ) = _extract_button_context(message)
            ctx.button_count = _btn_count
            ctx.button_urls = _btn_urls
            ctx.button_texts = _btn_texts
            ctx.button_urls_raw = _btn_urls_raw
            ctx.button_link_urls = list(_btn_urls)
            ctx.has_button_link = bool(_btn_urls)
        except Exception:
            pass

        try:
            ctx.is_forwarded = bool(
                getattr(message, "forward_origin", None)
                or getattr(message, "forward_from", None)
                or getattr(message, "forward_from_chat", None)
                or getattr(message, "forward_date", None)
                or getattr(message, "is_automatic_forward", False)
            )
            ctx.is_auto_fwd = bool(
                getattr(message, "is_automatic_forward", False))
            ctx.is_protected = bool(
                getattr(message, "has_protected_content", False))
        except Exception:
            pass

        try:
            _fu = getattr(message, "from_user", None)
            ctx.user_id = int(getattr(_fu, "id", 0) or 0) if _fu else 0
        except Exception:
            ctx.user_id = 0

        try:
            ctx.entity_urls = _extract_entity_urls(message)
            ctx.has_link_entity = bool(ctx.entity_urls)
        except Exception:
            pass

        try:
            ctx.vcard_urls = _extract_vcard_urls(message)
            ctx.venue_url = _extract_venue_url(message)
            _poll_text, _poll_count, _poll_urls = _extract_poll_text(message)
            ctx.poll_text = _poll_text
            ctx.poll_options_count = _poll_count
            ctx.poll_urls = _poll_urls
        except Exception:
            pass

        try:
            ctx.has_any_link = bool(
                ctx.has_link_entity
                or ctx.has_button_link
                or ctx.entity_urls
                or ctx.button_urls
                or ctx.vcard_urls
                or ctx.poll_urls
                or ctx.url_count
                or _contains_link_enhanced(
                    ctx.analysis_text, include_usernames=False
                )
            )
        except Exception:
            pass

        return ctx
    except Exception as e:
        logger.debug("_build_lite_context outer error: %s", e)
        raise


class MessageHandlers:
    _PRIVATE_HANDLERS_MAP: Dict[Any, str] = {
        "WAIT_GROUP_BAN": "handle_add_banned_word",
        "WAIT_GLOBAL_BAN": "handle_add_global_banned_word",
        "WAIT_REM_GROUP_BAN": "handle_remove_banned_word",
        "WAIT_REM_GLOBAL_BAN": "handle_remove_global_banned_word",
        "WAIT_REPLY_TRIGGER": "handle_add_reply",
        "WAIT_REPLY_RESPONSE": "handle_add_reply",
        "WAIT_REPLY_ADD": "handle_add_reply",
        "WAIT_REPLY_REMOVE": "handle_remove_reply",
        "WAIT_CHANNEL": "_handle_wait_channel_text",
        "WAIT_ADD_CHANNEL": "_handle_wait_channel_text",
        "ADDING_POSTS": "_handle_adding_posts_text",
        "WAIT_POST": "_handle_adding_posts_text",
        "SUPPORT_MODE": "_handle_support_mode_text",
        "WAIT_AUTO_KEY": "_handle_wait_auto_key_text",
        "WAIT_AUTO_DEL": "_handle_wait_auto_del_text",
        "WAIT_PENALTY_DURATION": "_handle_wait_penalty_duration_text",
        "WAIT_GITHUB_URL": "_handle_wait_github_url_text",
        "WAIT_LOG_CH": "_handle_wait_log_ch_text",
    }

    @staticmethod
    async def handle_group(update, context):
        if (not update or not update.effective_chat
                or not update.effective_message):
            return
        chat_id = update.effective_chat.id
        limiter = None
        limiter_acquired = False
        try:
            limiter, limiter_acquired = await _acquire_group_limiter(chat_id)
            await MessageHandlers._handle_group_impl(update, context)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("❌ handle_group unexpected error")
        finally:
            await _release_group_limiter(limiter, limiter_acquired)

    @staticmethod
    async def handle_edited(update, context):
        if update is None or not update.effective_chat:
            return
        if not update.edited_message:
            return
        if update.effective_message is None:
            return
        chat_id = update.effective_chat.id
        limiter = None
        limiter_acquired = False
        try:
            limiter, limiter_acquired = await _acquire_group_limiter(chat_id)
            await MessageHandlers._handle_group_impl(
                update, context, skip_flood=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("❌ handle_edited error")
        finally:
            await _release_group_limiter(limiter, limiter_acquired)

    @staticmethod
    async def _apply_slow_mode(context, chat_id, settings):
        global _SLOW_MODE_UNSUPPORTED, _SLOW_MODE_LAST_WARN_TS
        if not _SLOW_MODE_AUTO:
            return
        if _SLOW_MODE_UNSUPPORTED:
            return
        _slow_started = time.monotonic()
        try:
            slow_on = _as_bool(settings.get('slow_mode', 0), False)
            try:
                slow_secs = int(
                    settings.get('slow_mode_seconds', 0) or 0)
            except (TypeError, ValueError):
                slow_secs = 0
            bd = context.bot_data
            if (isinstance(bd, dict)
                    and len(bd) > _BOT_DATA_SLOW_MODE_PRUNE_THRESHOLD):
                now_ts = time.monotonic()
                last_prune = bd.get("_slow_prune_last_ts", 0.0)
                if not isinstance(last_prune, (int, float)):
                    last_prune = 0.0
                if (now_ts - last_prune
                        >= _BOT_DATA_SLOW_MODE_PRUNE_COOLDOWN):
                    prefix = "_slow_applied_"
                    stale = [
                        k for k in list(bd.keys())
                        if isinstance(k, str) and k.startswith(prefix)
                    ]
                    for k in stale[:max(1, len(stale) // 2)]:
                        bd.pop(k, None)
                    bd["_slow_prune_last_ts"] = now_ts
            cache_key = f"_slow_applied_{chat_id}"
            try:
                if isinstance(bd, dict):
                    last_applied = bd.get(cache_key, -1)
                else:
                    last_applied = -1
            except Exception:
                last_applied = -1
            target = slow_secs if (slow_on and slow_secs > 0) else 0
            if target < 0:
                target = 0
            if target > 3600:
                target = 3600
            if target == last_applied:
                return
            if target == 0 and last_applied in (0, -1):
                return
            _SLOW_ALLOWED = (10, 30, 60, 300, 900, 3600)
            if target <= 0:
                _target_tg = 0
            else:
                _target_tg = min(
                    _SLOW_ALLOWED, key=lambda x: abs(x - target))
            _fn = getattr(
                context.bot, "set_chat_slow_mode_delay", None)
            if not callable(_fn):
                # Telegram Bot API has no setChatSlowModeDelay method.
                # Do not issue a guaranteed-failing raw HTTP request.
                _SLOW_MODE_UNSUPPORTED = True
                logger.warning(
                    "⚠️ SLOW-MODE: معطّل — "
                    "set_chat_slow_mode_delay غير متاح في Telegram Bot API")
                return

            try:
                await _fn(
                    chat_id=chat_id, slow_mode_delay=_target_tg)
            except Exception as _e:
                _api_error = str(_e)
                _err_lower = _api_error.lower()
                _method_unsupported = (
                    "method not found" in _err_lower
                    or "unknown method" in _err_lower
                    or (
                        "setchatslowmodedelay" in _err_lower
                        and (
                            "not found" in _err_lower
                            or "404" in _err_lower
                        )
                    )
                )
                if _method_unsupported:
                    _SLOW_MODE_UNSUPPORTED = True
                    logger.warning(
                        "⚠️ SLOW-MODE: معطّل — "
                        "Telegram Bot API لا يوفّر "
                        "setChatSlowModeDelay | err=%s",
                        _api_error)
                else:
                    _warn_now = time.monotonic()
                    if _warn_now - _SLOW_MODE_LAST_WARN_TS >= 60.0:
                        _SLOW_MODE_LAST_WARN_TS = _warn_now
                        _safe_error = re.sub(
                            r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b",
                            "<TOKEN>", _api_error)
                        logger.warning(
                            "🐌 SLOW-MODE API failed | chat=%s elapsed=%.0fms err=%s",
                            chat_id, (_warn_now - _slow_started) * 1000.0,
                            _safe_error[:160])
                return

            try:
                if isinstance(context.bot_data, dict):
                    context.bot_data[cache_key] = target
                    context.bot_data.pop(
                        f"_slow_warn_{chat_id}", None)
            except Exception:
                pass
            logger.info(
                "🐌 SLOW-MODE | chat=%s requested=%d applied=%d",
                chat_id, target, _target_tg)
        except Exception as e:
            logger.debug("_apply_slow_mode: %s", e)

    @staticmethod
    async def _handle_group_impl(update, context, skip_flood=False):
        if not update.effective_chat or not update.effective_message:
            return
        chat_id = update.effective_chat.id
        _stage_t0 = time.monotonic()
        await _lazy_init_columns(bot=context.bot)
        _stage_ms = (time.monotonic() - _stage_t0) * 1000
        if _stage_ms >= 500:
            logger.warning("⏱️ GROUP-STAGE lazy_init_columns=%.0fms | chat=%s", _stage_ms, chat_id)
        _stage_t0 = time.monotonic()
        message = update.effective_message
        is_anonymous = False
        if update.effective_user:
            user_id = update.effective_user.id
        elif getattr(message, 'sender_chat', None) is not None:
            user_id = message.sender_chat.id
            is_anonymous = True
        else:
            return
        try:
            ctx = await asyncio.wait_for(
                asyncio.to_thread(_MessageContext, message),
                timeout=_CONTEXT_BUILD_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "⏱️ CONTEXT-TIMEOUT | chat=%s msg=%s >%.1fs — بناء LITE context",
                chat_id, getattr(message, "message_id", "?"),
                _CONTEXT_BUILD_TIMEOUT_SEC,
            )
            try:
                ctx = await asyncio.wait_for(
                    asyncio.to_thread(_build_lite_context, message),
                    timeout=1.0,
                )
                logger.info(
                    "✅ LITE context جاهز | chat=%s msg=%s len=%d btns=%d fwd=%s",
                    chat_id, getattr(message, "message_id", "?"),
                    len(ctx.analysis_text),
                    ctx.button_count, ctx.is_forwarded,
                )
            except Exception as _le:
                logger.error(
                    "❌ LITE context فشل أيضاً | chat=%s msg=%s err=%s",
                    chat_id, getattr(message, "message_id", "?"), _le,
                )
                return
        except Exception as e:
            logger.debug("_MessageContext build failed: %s", e)
            return
        _stage_ms = (time.monotonic() - _stage_t0) * 1000
        if _stage_ms >= 500:
            logger.warning("⏱️ GROUP-STAGE context_build=%.0fms | chat=%s", _stage_ms, chat_id)
        try:
            METRICS.increment_messages()
        except Exception:
            pass

        _stage_t0 = time.monotonic()
        settings, _preloaded_ars = await _get_batched_message_settings(
            chat_id)
        _stage_ms = (time.monotonic() - _stage_t0) * 1000
        if _stage_ms >= 500:
            logger.warning("⏱️ GROUP-STAGE settings_load=%.0fms | chat=%s", _stage_ms, chat_id)
        _stage_t0 = time.monotonic()
        if not isinstance(settings, dict):
            settings = {}

        _df_raw = settings.get('delete_forwarded')
        _df_bool = _as_bool(_df_raw, False)
        _protected_fb = _as_bool(
            settings.get('delete_protected_forward'), False)
        _protected_any = _as_bool(
            settings.get('delete_protected_any'), False)
        _spam_enabled = _as_bool(
            settings.get('delete_spam_score', True), True)
        _postbot_enabled = _as_bool(
            settings.get('delete_postbot_pattern', 0), False)
        _at_channel_enabled = _as_bool(
            settings.get('delete_at_channel', 0), False)
        _tg_scheme_enabled = _as_bool(
            settings.get('delete_tg_scheme', 1), True)
        _button_links_enabled = (
            _FORCE_DELETE_BUTTON_LINKS
            or _as_bool(settings.get('delete_button_links', 1), True))
        _emails_enabled = _as_bool(
            settings.get('delete_emails', 0), False)
        _polls_enabled = _as_bool(
            settings.get('delete_polls', 0), False)
        _banned_words_enabled = _as_bool(
            settings.get('delete_banned_words', 0), False)

        _antiflood_enabled = _as_bool(
            settings.get('antiflood_enabled', 0), False)
        if (_antiflood_enabled and _ANTIFLOOD_ENABLED
                and not is_anonymous and not skip_flood):
            try:
                _af_max_raw = settings.get(
                    'antiflood_messages', _FLOOD_DEFAULT_MESSAGES)
                _af_win_raw = settings.get(
                    'antiflood_seconds', _FLOOD_DEFAULT_WINDOW)
                try:
                    _af_max = int(
                        _af_max_raw or _FLOOD_DEFAULT_MESSAGES)
                except (TypeError, ValueError):
                    _af_max = _FLOOD_DEFAULT_MESSAGES
                try:
                    _af_win = float(
                        _af_win_raw or _FLOOD_DEFAULT_WINDOW)
                except (TypeError, ValueError):
                    _af_win = float(_FLOOD_DEFAULT_WINDOW)
                _is_flood = await _check_flood(
                    chat_id, user_id, _af_max, _af_win)
                if _is_flood:
                    if _DEBUG_DIAG:
                        logger.warning(
                            "🌊 FLOOD | chat=%s user=%s max=%d "
                            "win=%.1fs",
                            chat_id, user_id, _af_max, _af_win)
                    await MessageHandlers._delete_and_warn(
                        update, context, chat_id, user_id,
                        "antiflood", settings, is_anonymous=False)
                    return
            except Exception as e:
                logger.debug("flood check: %s", e)

        _stage_ms = (time.monotonic() - _stage_t0) * 1000
        if _stage_ms >= 500:
            logger.warning("⏱️ GROUP-STAGE antiflood=%.0fms | chat=%s", _stage_ms, chat_id)
        _stage_t0 = time.monotonic()
        try:
            await MessageHandlers._apply_slow_mode(
                context, chat_id, settings)
        except Exception as e:
            logger.debug("slow_mode apply: %s", e)
        _stage_ms = (time.monotonic() - _stage_t0) * 1000
        if _stage_ms >= 500:
            logger.warning("⏱️ GROUP-STAGE slow_mode=%.0fms | chat=%s", _stage_ms, chat_id)
        _stage_t0 = time.monotonic()

        det = get_forward_detection_reason(message)
        _det_fwd = _as_bool(det.get('is_forwarded', False), False)
        _det_protected = _as_bool(
            det.get('is_protected', False), False)
        _det_auto = _as_bool(
            det.get('has_automatic_forward', False), False)
        forward_hint = _as_bool(det.get('has_hint', False), False)
        if _det_fwd and not ctx.is_forwarded:
            ctx.is_forwarded = True
        if _det_protected and not ctx.is_protected:
            ctx.is_protected = True
        if _det_auto and not ctx.is_auto_fwd:
            ctx.is_auto_fwd = True
        is_protected_forward = (
            _protected_fb and ctx.is_protected and forward_hint
            and not ctx.is_forwarded)
        is_protected_any_fwd = (
            _protected_any and ctx.is_protected and not ctx.is_forwarded
            and not is_protected_forward)

        _spam_score = 0
        _spam_reasons: List[str] = []
        _spam_layer_scores: Dict[str, float] = {}
        _verdict = None
        _analysis_mode = "text-only"
        # 🆕 v7.9.20 PERF-PARALLEL-ANALYSIS: متغيرات لـ parallel path.
        # _postbot_done_parallel=True يعني أن postbot حُسب بالتوازي مع
        # spam_score فيجب تخطّي الكتلة التسلسلية اللاحقة.
        _postbot_done_parallel = False
        _postbot_match_raw = False
        _postbot_hard_conf = 0

        if _spam_enabled:
            _has_media = any([
                getattr(message, 'photo', None),
                getattr(message, 'video', None),
                getattr(message, 'voice', None),
                getattr(message, 'audio', None),
                getattr(message, 'document', None),
                getattr(message, 'animation', None),
                getattr(message, 'video_note', None),
                getattr(message, 'sticker', None),
            ])

            if _has_media:
                if _MULTILAYER_ENABLED and _HAS_ASYNC_DETECTORS:
                    try:
                        _verdict = await asyncio.wait_for(
                            analyze_message_full_async(
                                message, bot=context.bot),
                            timeout=_SPAM_ASYNC_TIMEOUT)
                        if _verdict is not None:
                            _spam_score = int(
                                getattr(_verdict, "total_score", 0) or 0)
                            _spam_layer_scores = dict(
                                getattr(
                                    _verdict, "layer_scores", {}) or {})
                            try:
                                for _layer, _reasons in (
                                    getattr(
                                        _verdict, "layer_reasons", {}) or {}
                                ).items():
                                    for _r in (_reasons or []):
                                        _spam_reasons.append(
                                            f"{_layer}:{_r}")
                            except Exception:
                                pass
                            _analysis_mode = "multilayer-async"
                    except asyncio.TimeoutError:
                        logger.warning(
                            "⚠️ SPAM-TIMEOUT | chat=%s user=%s | "
                            "%.1fs exceeded — fallback text-only",
                            chat_id, user_id, _SPAM_ASYNC_TIMEOUT)
                        _verdict = None
                        _analysis_mode = "text-only-timeout"
                    except Exception as e:
                        logger.debug("multilayer async error: %s", e)
                        _verdict = None
                elif _MULTILAYER_ENABLED and analyze_message_full is not None:
                    try:
                        _verdict = await _run_sync_in_pool(
                            analyze_message_full, message, context.bot,
                            timeout=_SPAM_ASYNC_TIMEOUT)
                        if _verdict is not None:
                            _spam_score = int(
                                getattr(_verdict, "total_score", 0) or 0)
                            _spam_layer_scores = dict(
                                getattr(
                                    _verdict, "layer_scores", {}) or {})
                            try:
                                for _layer, _reasons in (
                                    getattr(
                                        _verdict, "layer_reasons", {}) or {}
                                ).items():
                                    for _r in (_reasons or []):
                                        _spam_reasons.append(
                                            f"{_layer}:{_r}")
                            except Exception:
                                pass
                            _analysis_mode = (
                                "multilayer-sync-pool-DEGRADED")
                    except asyncio.TimeoutError:
                        logger.warning(
                            "⚠️ multilayer sync pool: TIMEOUT (%.1fs) | "
                            "chat=%s user=%s — fallback to text-only",
                            _SPAM_ASYNC_TIMEOUT, chat_id, user_id)
                        _verdict = None
                        _analysis_mode = "text-only-timeout"
                    except Exception as e:
                        logger.debug("multilayer sync-pool error: %s", e)
                        _verdict = None

                if _verdict is None:
                    try:
                        _spam_score, _spam_reasons = await asyncio.wait_for(
                            asyncio.to_thread(_compute_spam_score, ctx),
                            timeout=_TEXT_SCORE_TIMEOUT_SEC,
                        )
                    except asyncio.TimeoutError:
                        logger.warning(
                            "⏱️ TEXT-SCORE-TIMEOUT (media fallback) | "
                            "chat=%s user=%s >%.1fs",
                            chat_id, user_id, _TEXT_SCORE_TIMEOUT_SEC)
                        _spam_score = 0
                        _spam_reasons = []
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        logger.debug("spam_score (media fallback): %s", e)
                        _spam_score = 0
                        _spam_reasons = []
            else:
                _text_len = len(ctx.analysis_text or "")
                if _text_len > _TEXT_SCORE_MAX_CHARS:
                    logger.warning(
                        "⏭️ TEXT-SCORE-SKIP: text too long (%d chars) | "
                        "chat=%s user=%s | تجاوز compute_spam_score",
                        _text_len, chat_id, user_id)
                    _spam_score = 0
                    _spam_reasons = []
                    _analysis_mode = "text-only-skipped-too-long"
                else:
                    # 🆕 v7.9.20 PERF-PARALLEL-ANALYSIS: تشغيل spam_score
                    # و postbot بالتوازي بدل التسلسل. كلتا الدالتين تقرآن
                    # ctx.analysis_text فقط (لا mutation) → آمنة بالتوازي.
                    # توفير ~500ms لكل رسالة (700ms بدل 1200ms متسلسلة).
                    _text_for_postbot_local = (
                        ctx.analysis_text or "")[:_POSTBOT_TEXT_MAX_CHARS]
                    _postbot_eligible_local = (
                        len(_text_for_postbot_local)
                        >= _POSTBOT_MIN_TEXT_CHARS)

                    if _postbot_eligible_local:
                        async def _run_spam_par():
                            try:
                                return await asyncio.wait_for(
                                    asyncio.to_thread(
                                        _compute_spam_score, ctx),
                                    timeout=_TEXT_SCORE_TIMEOUT_SEC,
                                )
                            except asyncio.TimeoutError:
                                logger.warning(
                                    "⏱️ TEXT-SCORE-TIMEOUT (parallel) | "
                                    "chat=%s user=%s >%.1fs",
                                    chat_id, user_id,
                                    _TEXT_SCORE_TIMEOUT_SEC)
                                return (0, [])
                            except asyncio.CancelledError:
                                raise
                            except Exception as e:
                                logger.debug(
                                    "spam_score (parallel): %s", e)
                                return (0, [])

                        async def _run_postbot_par():
                            try:
                                return await asyncio.wait_for(
                                    asyncio.to_thread(
                                        _postbot_analyze_full,
                                        _text_for_postbot_local,
                                        button_count=ctx.button_count,
                                        button_urls=ctx.button_urls,
                                    ),
                                    timeout=_TEXT_SCORE_TIMEOUT_SEC,
                                )
                            except asyncio.TimeoutError:
                                logger.warning(
                                    "⏱️ POSTBOT-TIMEOUT (parallel) | "
                                    "chat=%s user=%s >%.1fs",
                                    chat_id, user_id,
                                    _TEXT_SCORE_TIMEOUT_SEC)
                                return (0, False)
                            except asyncio.CancelledError:
                                raise
                            except Exception as e:
                                logger.debug(
                                    "postbot (parallel): %s", e)
                                return (0, False)

                        try:
                            _spam_par_res, _pb_par_res = (
                                await asyncio.gather(
                                    _run_spam_par(),
                                    _run_postbot_par(),
                                )
                            )
                            _spam_score, _spam_reasons = _spam_par_res
                            _postbot_hard_conf = _pb_par_res[0]
                            _postbot_match_raw = _pb_par_res[1]
                            _postbot_done_parallel = True
                            _analysis_mode = "text-only-parallel"
                        except asyncio.CancelledError:
                            raise
                        except Exception as e:
                            logger.warning(
                                "⚠️ parallel gather فشل (%s) — "
                                "fallback spam-only", str(e)[:80])
                            _spam_score = 0
                            _spam_reasons = []
                            _analysis_mode = "text-only-async"
                    else:
                        # postbot غير مؤهل (نص قصير) — spam فقط
                        try:
                            _spam_score, _spam_reasons = (
                                await asyncio.wait_for(
                                    asyncio.to_thread(
                                        _compute_spam_score, ctx),
                                    timeout=_TEXT_SCORE_TIMEOUT_SEC,
                                ))
                            _analysis_mode = "text-only-async"
                        except asyncio.TimeoutError:
                            logger.warning(
                                "⏱️ TEXT-SCORE-TIMEOUT | chat=%s "
                                "user=%s | %.1fs exceeded",
                                chat_id, user_id,
                                _TEXT_SCORE_TIMEOUT_SEC)
                            _spam_score = 0
                            _spam_reasons = []
                            _analysis_mode = "text-only-timeout"
                        except asyncio.CancelledError:
                            raise
                        except Exception as e:
                            logger.debug(
                                "spam_score (text-only-async): %s", e)
                            _spam_score = 0
                            _spam_reasons = []

        _is_spam = (
            _spam_enabled and _spam_score >= SPAM_SCORE_THRESHOLD)

        if _postbot_done_parallel:
            # 🆕 v7.9.20: postbot حُسب بالتوازي بالفعل — تخطّي الكتلة.
            pass
        else:
            _postbot_hard_conf = 0
            _postbot_match = False
            _postbot_match_raw = False
            try:
                _text_for_postbot = (ctx.analysis_text or "")[:_POSTBOT_TEXT_MAX_CHARS]
                if len(_text_for_postbot) >= _POSTBOT_MIN_TEXT_CHARS:
                    _postbot_hard_conf, _postbot_match_raw = (
                        await asyncio.wait_for(
                            asyncio.to_thread(
                                _postbot_analyze_full,
                                _text_for_postbot,
                                button_count=ctx.button_count,
                                button_urls=ctx.button_urls,
                            ),
                            timeout=_TEXT_SCORE_TIMEOUT_SEC,
                        )
                    )
            except asyncio.TimeoutError:
                logger.warning(
                    "⏱️ POSTBOT-TIMEOUT | chat=%s user=%s >%.1fs",
                    chat_id, user_id, _TEXT_SCORE_TIMEOUT_SEC)
                _postbot_hard_conf = 0
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug("postbot analyze: %s", e)
                _postbot_hard_conf = 0
        _stage_ms = (time.monotonic() - _stage_t0) * 1000
        if _stage_ms >= 500:
            logger.warning("⏱️ GROUP-STAGE spam_and_postbot=%.0fms | chat=%s", _stage_ms, chat_id)
        _stage_t0 = time.monotonic()
        _postbot_hard_block = (
            _postbot_hard_conf >= POSTBOT_AUTO_BLOCK_CONFIDENCE)
        # 🆕 v7.9.18: match مُحسوب بالفعل من _postbot_analyze_full.
        # فقط لو _postbot_enabled=False نُلغي الـ match (تحافظ على السلوك
        # السابق حيث كان _postbot_match يُحسب فقط إذا enabled).
        if _postbot_enabled:
            _postbot_match = bool(_postbot_match_raw)
        else:
            _postbot_match = False

        if _postbot_hard_block:
            logger.warning(
                "🤖 POSTBOT-HARD-BLOCK | chat=%s user=%s msg=%s "
                "conf=%d/%d | buttons=%d strong=%d promo=%d cta=%d "
                "spam_emoji=%d | mode=%s",
                chat_id, user_id, message.message_id,
                _postbot_hard_conf, POSTBOT_AUTO_BLOCK_CONFIDENCE,
                ctx.button_count, ctx.strong_word_count,
                ctx.promo_word_count, ctx.cta_count,
                ctx.spam_emoji_count, _analysis_mode)

        if _analysis_mode.startswith("multilayer"):
            _shield_log_fn = (
                logger.info if _spam_score > 0 else logger.debug)
            _shield_log_fn(
                "🛡️ SHIELD | chat=%s user=%s msg=%s | "
                "total=%.1f | mode=%s | layers=%s",
                chat_id, user_id, message.message_id,
                float(_spam_score), _analysis_mode,
                {k: round(v, 1)
                 for k, v in _spam_layer_scores.items() if v > 0})

        if _DEBUG_DIAG:
            will_delete_fwd = _df_bool and (
                ctx.is_forwarded or ctx.is_auto_fwd
                or is_protected_forward or is_protected_any_fwd)
            _log_level = (
                logging.WARNING
                if (will_delete_fwd or _is_spam or _postbot_match
                    or _postbot_hard_block)
                else logging.INFO)
            logger.log(
                _log_level,
                "🚨 DIAG | chat=%s user=%s msg=%s%s | "
                "txt=%s cap=%s poll=%d analysis=%d | "
                "photo=%s video=%s btns=%d | "
                "prot=%s auto_fwd=%s | df=%r/%s | "
                "spam_en=%s score=%d is_spam=%s mode=%s | "
                "postbot_en=%s match=%s hard_conf=%d hard_block=%s | "
                "has_link=%s btn_links=%d ent_links=%d | "
                "vcard=%d venue=%s poll_urls=%d hidden=%d bidi=%d | "
                "mixed_scripts=%s | "
                "url_count=%d tg_links=%d strong=%d medium=%d | "
                "arabic=%d cta=%d | antiflood_en=%s",
                chat_id, user_id, message.message_id,
                " [ANON]" if is_anonymous else "",
                bool(ctx.text), bool(ctx.caption),
                ctx.poll_options_count, len(ctx.analysis_text),
                bool(getattr(message, 'photo', None)),
                bool(getattr(message, 'video', None)),
                ctx.button_count,
                ctx.is_protected, ctx.is_auto_fwd,
                _df_raw, _df_bool,
                _spam_enabled, _spam_score, _is_spam, _analysis_mode,
                _postbot_enabled, _postbot_match,
                _postbot_hard_conf, _postbot_hard_block,
                ctx.has_any_link,
                len(ctx.button_link_urls), len(ctx.entity_urls),
                len(ctx.vcard_urls), bool(ctx.venue_url),
                len(ctx.poll_urls), ctx.hidden_char_count,
                ctx.bidi_count, ctx.mixed_scripts,
                ctx.url_count, ctx.telegram_link_count,
                ctx.strong_word_count, ctx.medium_word_count,
                ctx.arabic_spam_count, ctx.cta_count,
                _antiflood_enabled)

        if _as_bool(settings.get('delete_service'), False):
            if message.new_chat_members or message.left_chat_member:
                await _safe_delete_message(
                    context.bot, chat_id, message.message_id,
                    context=context)
                return

        if _HAS_AUTO_BLOCK:
            try:
                _fwd_ab = get_forward_info(message)
                _source_id = (
                    _fwd_ab.get("original_chat_id")
                    or _fwd_ab.get("original_user_id")
                    or _fwd_ab.get("sender_chat_id"))
                if _source_id is not None:
                    if await _is_source_blocked(_source_id):
                        logger.warning(
                            "🚫 AUTO-BLOCKED-SOURCE | chat=%s msg=%s | "
                            "source_id=%s name=%r",
                            chat_id, message.message_id,
                            _source_id, _fwd_ab.get("original_name"))
                        await MessageHandlers._delete_and_warn(
                            update, context, chat_id, user_id,
                            "postbot_forward", settings,
                            is_anonymous=is_anonymous)
                        return
            except Exception as e:
                logger.debug("auto-block check: %s", e)

        if _FORCE_DELETE_POSTBOT_FORWARDS:
            try:
                _is_pb, _pb_info = _is_postbot_forward(message)
                if _is_pb:
                    logger.warning(
                        "📰 POSTBOT-FORWARD-DELETE | chat=%s user=%s "
                        "msg=%s",
                        chat_id, user_id, message.message_id)
                    await MessageHandlers._delete_and_warn(
                        update, context, chat_id, user_id,
                        "postbot_forward", settings,
                        is_anonymous=is_anonymous)
                    return
            except Exception as e:
                logger.debug("postbot forward check: %s", e)

        _primary_moderation_violation = _resolve_primary_moderation_violation(
            delete_forwarded=_df_bool,
            is_forwarded=ctx.is_forwarded,
            is_auto_forwarded=ctx.is_auto_fwd,
            is_protected_forward=is_protected_forward,
            is_protected_any_forward=is_protected_any_fwd,
            button_links_enabled=_button_links_enabled,
            has_button_link=ctx.has_button_link,
            postbot_hard_block=_postbot_hard_block,
        )
        if _primary_moderation_violation == "forwarded":
            logger.warning(
                "↩️ FORWARDED-MESSAGE-DELETE | chat=%s user=%s msg=%s "
                "buttons=%d auto=%s protected=%s",
                chat_id, user_id, message.message_id,
                ctx.button_count, ctx.is_auto_fwd, ctx.is_protected)
            await MessageHandlers._delete_and_warn(
                update, context, chat_id, user_id,
                "forwarded", settings, is_anonymous=is_anonymous)
            return

        if _primary_moderation_violation == "button_link":
            logger.warning(
                "🔘 BUTTON-LINK-DELETE | chat=%s user=%s msg=%s | "
                "buttons=%d | urls=%s",
                chat_id, user_id, message.message_id,
                ctx.button_count, ctx.button_link_urls[:3])
            await MessageHandlers._delete_and_warn(
                update, context, chat_id, user_id,
                "button_link", settings, is_anonymous=is_anonymous)
            return

        if _primary_moderation_violation == "postbot_pattern":
            await MessageHandlers._delete_and_warn(
                update, context, chat_id, user_id,
                "postbot_pattern", settings, is_anonymous=is_anonymous)
            return

        if _is_spam:
            await MessageHandlers._delete_and_warn(
                update, context, chat_id, user_id,
                "spam_score", settings, is_anonymous=is_anonymous)
            return

        if _postbot_enabled and _postbot_match:
            await MessageHandlers._delete_and_warn(
                update, context, chat_id, user_id,
                "postbot_pattern", settings, is_anonymous=is_anonymous)
            return

        if _polls_enabled and ctx.poll_urls:
            await MessageHandlers._delete_and_warn(
                update, context, chat_id, user_id,
                "poll_link", settings, is_anonymous=is_anonymous)
            return

        if _as_bool(settings.get('delete_links'), False):
            if ctx.has_any_link:
                await MessageHandlers._delete_and_warn(
                    update, context, chat_id, user_id,
                    "link", settings, is_anonymous=is_anonymous)
                return

        if _at_channel_enabled and _contains_at_channel(ctx.normalized_text):
            await MessageHandlers._delete_and_warn(
                update, context, chat_id, user_id,
                "at_channel", settings, is_anonymous=is_anonymous)
            return

        if _tg_scheme_enabled and _contains_tg_scheme(ctx.normalized_text):
            await MessageHandlers._delete_and_warn(
                update, context, chat_id, user_id,
                "tg_scheme", settings, is_anonymous=is_anonymous)
            return

        if _emails_enabled and _contains_email(ctx.normalized_text):
            await MessageHandlers._delete_and_warn(
                update, context, chat_id, user_id,
                "email", settings, is_anonymous=is_anonymous)
            return

        if _as_bool(settings.get('mentions'), False):
            try:
                has_mention = TextUtils.contains_mention(
                    ctx.normalized_text)
            except Exception:
                has_mention = False
            if has_mention:
                await MessageHandlers._delete_and_warn(
                    update, context, chat_id, user_id,
                    "mention", settings, is_anonymous=is_anonymous)
                return

        if _banned_words_enabled:
            matched = None
            bwm_handled = False

            if _HAS_BWM and BannedWordsManager is not None:
                try:
                    bwm_result = await _bwm_check_nonblocking(
                        ctx.analysis_text, chat_id)
                    # Empty string = completed scan/no match; None = failure
                    # or timeout, so allow the legacy fallback to retry.
                    bwm_handled = bwm_result is not None
                    matched = bwm_result or None
                except asyncio.CancelledError:
                    raise
                except Exception as _e_bwm:
                    logger.warning(
                        "⚠️ BannedWordsManager (executor) فشل — "
                        "fallback للنظام القديم: %s", _e_bwm)
                    matched = None
                    bwm_handled = False

            if matched is None and not bwm_handled:
                try:
                    banned_words = await asyncio.wait_for(
                        get_banned_words_cached(chat_id),
                        timeout=1.5,
                    )
                except Exception:
                    banned_words = None
                if banned_words:
                    for bw in banned_words:
                        if _contains_banned_word(
                                ctx.analysis_text, bw):
                            matched = bw
                            break

            if matched:
                logger.warning(
                    "🚫 BANNED-MATCH | chat=%s user=%s word=%r "
                    "text=%r",
                    chat_id, user_id, matched,
                    ctx.analysis_text[:80])
                # v7.18.63 ANTIEVASION: سطر BANNED-HIT مع النص المطبَّع
                # (word + normalized[:60]) — لكشف false positives فورًا.
                try:
                    _hit_norm = _normalize_text(
                        ctx.analysis_text).lower()
                except Exception:
                    _hit_norm = ctx.analysis_text[:60]
                logger.info(
                    "🎯 BANNED-HIT | chat=%s word=%r normalized=%r "
                    "action=delete",
                    chat_id, matched, _hit_norm[:60])
                await MessageHandlers._delete_and_warn(
                    update, context, chat_id, user_id,
                    "banned_word", settings, is_anonymous=is_anonymous)
                return

        try:
            max_len = int(settings.get('max_message_length', 0) or 0)
        except (TypeError, ValueError):
            max_len = 0
        if max_len > 0 and len(ctx.normalized_text) > max_len:
            await MessageHandlers._delete_and_warn(
                update, context, chat_id, user_id,
                "max_len", settings, is_anonymous=is_anonymous)
            return

        for attr, setting_key, vtype in _MEDIA_SETTINGS_MAP:
            media = getattr(message, attr, None)
            if not media:
                continue
            if not _as_bool(settings.get(setting_key), False):
                continue
            await MessageHandlers._delete_and_warn(
                update, context, chat_id, user_id,
                vtype, settings, is_anonymous=is_anonymous)
            return

        _stage_ms = (time.monotonic() - _stage_t0) * 1000
        if _stage_ms >= 500:
            logger.warning("⏱️ GROUP-STAGE moderation_rules=%.0fms | chat=%s", _stage_ms, chat_id)
        _stage_t0 = time.monotonic()
        translate_source = ctx.text or ctx.caption
        if translate_source and not is_anonymous:
            try:
                translated = await _detect_and_translate(
                    update, context, chat_id, user_id, translate_source)
                if translated:
                    lang = await _ensure_lang(update, context)
                    await _send_translation_reply(
                        context.bot, chat_id,
                        message.message_id, translated, lang,
                        context=context)
            except Exception:
                pass
        _stage_ms = (time.monotonic() - _stage_t0) * 1000
        if _stage_ms >= 500:
            logger.warning("⏱️ GROUP-STAGE translation=%.0fms | chat=%s", _stage_ms, chat_id)
        _stage_t0 = time.monotonic()

        _reply_source = ctx.text or ctx.caption
        if _reply_source and not is_anonymous:
            await MessageHandlers._process_auto_reply(
                update, context, chat_id, _reply_source, user_id,
                preloaded_ars=_preloaded_ars)
        _stage_ms = (time.monotonic() - _stage_t0) * 1000
        if _stage_ms >= 500:
            logger.warning("⏱️ GROUP-STAGE auto_reply=%.0fms | chat=%s", _stage_ms, chat_id)
    @staticmethod
    def _uses_violation_penalty_setting(violation_type):
        """Return whether a violation uses the group's general violation rule."""
        if violation_type in ('violation', 'violation_penalty'):
            return True
        special_types = {
            'flood', 'antiflood', 'night', 'night_mode',
            'delete_penalty', 'warn_penalty', 'postbot_pattern',
        }
        return (
            violation_type in getattr(DB, 'VALID_VIOLATION_TYPES', ())
            and violation_type not in special_types
        )

    @staticmethod
    def _get_penalty_duration(settings, violation_type):
        try:
            if violation_type in ('flood', 'antiflood'):
                raw = settings.get(
                    'antiflood_penalty_duration',
                    _FLOOD_DEFAULT_DURATION)
                return max(
                    _FLOOD_MIN_DURATION_SEC,
                    int(raw or _FLOOD_DEFAULT_DURATION))
            if violation_type in ('night', 'night_mode'):
                raw = settings.get(
                    'night_mode_action_duration', 3600)
                return max(_FLOOD_MIN_DURATION_SEC, int(raw or 3600))
            if MessageHandlers._uses_violation_penalty_setting(
                violation_type
            ):
                raw = settings.get('violation_penalty_duration')
                if raw is None:
                    raw = settings.get('auto_mute_duration', 3600)
                # Zero is the explicit permanent-duration setting.
                return max(0, int(raw))
            raw = settings.get('auto_mute_duration', 3600)
            return max(_FLOOD_MIN_DURATION_SEC, int(raw or 3600))
        except (TypeError, ValueError):
            return _FLOOD_DEFAULT_DURATION

    @staticmethod
    async def _get_violation_message(violation_type, lang):
        trans_key = f"violation_{violation_type}"
        default = _DEFAULT_VIOLATION_MESSAGES.get(
            violation_type, f"🚫 {violation_type}")
        return await _trans(trans_key, lang, default)

    @staticmethod
    async def _send_anonymous_warning(
        context, chat_id, violation_type, lang,
    ):
        try:
            vm = await MessageHandlers._get_violation_message(
                violation_type, lang)
            warn_title = await _trans(
                'violation_warning_title', lang, "⚠️")
            sent_msg = await safe_send(
                context.bot, chat_id,
                f"{warn_title}\n{vm}\n👻 <b>مشرف مجهول</b>",
                parse_mode='HTML')
            if sent_msg and getattr(sent_msg, 'message_id', None):
                _spawn_delete_after_delay(
                    context.bot, chat_id, sent_msg.message_id,
                    PENALTY_MESSAGE_DELETE_DELAY, context=context)
        except Exception:
            pass

    @staticmethod
    async def _send_user_warning(
        context, chat_id, user_name, violation_type, lang,
        violation_count,
    ):
        try:
            vm = await MessageHandlers._get_violation_message(
                violation_type, lang)
            warn_title = await _trans(
                'violation_warning_title', lang, "⚠️")
            count_label = await _trans(
                'violation_count_label', lang, "📊")
            delete_notice = await _trans(
                'violation_delete_notice', lang, "⏳")
            count_display = (
                str(violation_count) if violation_count is not None
                else "غير متاح")
            sent_msg = await safe_send(
                context.bot, chat_id,
                f"{warn_title}\n{vm}\n👤 {user_name}\n"
                f"{count_label}: {count_display}\n{delete_notice}",
                parse_mode='HTML')
            if sent_msg and getattr(sent_msg, 'message_id', None):
                _spawn_delete_after_delay(
                    context.bot, chat_id, sent_msg.message_id,
                    PENALTY_MESSAGE_DELETE_DELAY, context=context)
                logger.info(
                    "💬 WARNING sent | chat=%s violation=%s count=%s",
                    chat_id, violation_type, violation_count)
            else:
                logger.warning(
                    "⚠️ WARNING-SEND-EMPTY | chat=%s violation=%s — "
                    "safe_send returned None",
                    chat_id, violation_type)
        except Exception as _we:
            logger.warning(
                "⚠️ WARNING-SEND-FAILED | chat=%s violation=%s: %s",
                chat_id, violation_type, _we)

    @staticmethod
    async def _resolve_penalty(chat_id, violation_type, settings):
        penalty_rule = None
        try:
            penalty_rule = await DB.get_violation_penalty(
                chat_id, violation_type)
        except Exception as _penalty_db_error:
            logger.warning(
                "⚠️ penalty rule lookup failed | chat=%s violation=%s: %s",
                chat_id, violation_type, _penalty_db_error)
            # Distinguish an unavailable DB from a genuine missing rule.
            # The caller must preserve strikes rather than reset them.
            return None, None
        penalty_rule = _row_to_dict_local(penalty_rule)
        if penalty_rule:
            ptype = penalty_rule.get('penalty_type')
            if ptype == 'none':
                return None, 0
            if ptype in ('mute', 'ban', 'restrict', 'kick', 'warn'):
                try:
                    dur = int(
                        penalty_rule.get('duration_seconds') or 0)
                except (TypeError, ValueError):
                    dur = 0
                return ptype, dur
        if violation_type in ('flood', 'antiflood'):
            ptype = settings.get(
                'antiflood_penalty', _FLOOD_DEFAULT_PENALTY)
        elif violation_type in ('night', 'night_mode'):
            ptype = settings.get('night_mode_action', 'mute')
        elif MessageHandlers._uses_violation_penalty_setting(
            violation_type
        ):
            # Only a recorded administrator choice may override the
            # default. This also makes missing/legacy rows safe: three strikes
            # lead to the configured default mute, never an implicit "none".
            explicitly_configured = _as_bool(
                settings.get('violation_penalty_explicit', 0), False
            )
            ptype = (
                settings.get('violation_penalty', 'mute')
                if explicitly_configured else 'mute'
            )
        elif violation_type == 'delete_penalty':
            ptype = settings.get('delete_penalty', 'mute')
        elif violation_type == 'warn_penalty':
            ptype = settings.get('warn_penalty', 'mute')
        elif violation_type == 'postbot_pattern':
            ptype = settings.get(
                'postbot_pattern_penalty',
                settings.get('auto_penalty', 'mute'))
        else:
            ptype = settings.get('auto_penalty', 'mute')
        if ptype == 'none' or ptype is None:
            return None, 0
        if ptype not in ('mute', 'ban', 'restrict', 'kick', 'warn'):
            ptype = 'mute'
        duration = MessageHandlers._get_penalty_duration(
            settings, violation_type)

        try:
            override = await _get_penalty_duration_override(ptype)
            if override is not None:
                if override <= 0:
                    duration = 0
                else:
                    duration = override
                logger.debug(
                    "⏱️ penalty-duration-override | chat=%s "
                    "vtype=%s ptype=%s → %d",
                    chat_id, violation_type, ptype, duration)
        except Exception as _e:
            logger.debug(
                "penalty-duration-override lookup: %s", _e)

        return ptype, duration

    @staticmethod
    async def _delete_and_warn(
        update, context, chat_id, user_id,
        violation_type, settings, is_anonymous=False,
    ):
        _stage_started = time.monotonic()
        lang = await _ensure_lang(update, context)
        _log_moderation_stage(
            "language", _stage_started, chat_id, violation_type)
        message = update.effective_message
        if message is None:
            return
        message_preview = None
        try:
            message_preview = (
                (message.text or message.caption or "").strip()
                or None)
        except Exception:
            pass
        forward_info = None
        if violation_type in ('forwarded', 'postbot_forward'):
            try:
                forward_info = extract_forward_info(message)
            except Exception:
                pass

        # ═════════════════════════════════════════════════════════════
        # v7.18.60 FIX-PERM-AWARE-DELETE:
        # فحص صلاحيات الحذف أولاً (cache 300s). إذا ثبت أنه بلا
        # can_delete_messages → نتخطّى الحذف (<10ms) بدل انتظار 4s،
        # ونستمر بالتحذير والعقوبة (kick/ban/mute قد تنجح).
        # ═════════════════════════════════════════════════════════════
        delete_ok = False
        delete_attempted = False

        _stage_started = time.monotonic()
        _can_delete = await _check_bot_can_delete(context.bot, chat_id)
        _log_moderation_stage(
            "delete_permission", _stage_started, chat_id, violation_type)

        if _can_delete is False:
            logger.warning(
                "⏭️ SKIP-DELETE-NO-PERM | chat=%s msg=%s | "
                "violation=%s — البوت لا يملك can_delete_messages",
                chat_id, message.message_id, violation_type)
            delete_ok = False
            delete_attempted = False
        else:
            delete_attempted = True
            try:
                if message.message_id:
                    _stage_started = time.monotonic()
                    delete_ok = await _safe_delete_message(
                        context.bot, chat_id, message.message_id,
                        context=context, notify_owner=True)
                    _log_moderation_stage(
                        "telegram_delete", _stage_started,
                        chat_id, violation_type)
            except Exception as e:
                logger.error("delete exception: %s", e)
                delete_ok = False

        if delete_attempted and not delete_ok:
            logger.error(
                "⚠️ DELETE FAILED | chat=%s msg=%s violation=%s — "
                "نستمر بالتحذير والعقوبة",
                chat_id, message.message_id, violation_type)
            try:
                invalidate_bot_delete_perm_cache(chat_id)
            except Exception:
                pass
            try:
                should_notify = await _record_delete_failure(chat_id)
                if should_notify:
                    _spawn_tracked_task(
                        _notify_delete_permission_failure(
                            context, chat_id),
                        label="delete-perm-notify")
            except Exception:
                pass

        if _HAS_AUTO_BLOCK and violation_type in (
            'postbot_forward', 'forwarded', 'spam_score',
        ):
            try:
                _fwd = get_forward_info(message)
                _origin_type = (_fwd.get("origin_type") or "").lower()
                if _origin_type in ("user", "hidden_user"):
                    pass
                else:
                    _source_id = (
                        _fwd.get("original_chat_id")
                        or _fwd.get("sender_chat_id")
                        or _fwd.get("original_user_id"))
                    if _source_id is not None:
                        try:
                            _source_int = int(_source_id)
                        except (TypeError, ValueError):
                            _source_int = None
                        if _source_int is not None and _source_int < 0:
                            await _add_blocked_source(
                                source_id=_source_id,
                                source_type=_origin_type or "channel",
                                source_name=(
                                    _fwd.get("original_name") or ""),
                                reason=f"auto:{violation_type}")
            except Exception as e:
                logger.debug("auto-add blacklist: %s", e)
        if FEATURE_LOG_DELETIONS:
            try:
                if await _can_send_log(chat_id):
                    if is_anonymous:
                        user_first = "مشرف مجهول"
                        user_username = None
                    elif update.effective_user:
                        user_first = (
                            getattr(
                                update.effective_user,
                                'first_name', None)
                            or "User")
                        user_username = getattr(
                            update.effective_user, 'username', None)
                    else:
                        user_first = "Unknown"
                        user_username = None
                    log_text = _build_delete_log_text(
                        chat_id=chat_id, user_id=user_id,
                        user_first_name=user_first,
                        user_username=user_username,
                        violation_type=violation_type,
                        forward_info=forward_info,
                        message_preview=message_preview,
                        is_anonymous=is_anonymous)
                    await _dispatch_log(
                        partial(
                            notify_group_log, context, chat_id, log_text),
                        label="del" + "ete-" + str(violation_type))
            except Exception as e:
                logger.warning("group_log spawn: %s", e)
        if (forward_info and not is_anonymous
                and _should_notify_forward(context, chat_id)):
            try:
                owner_id = int(
                    getattr(CONFIG, 'PRIMARY_OWNER_ID', 0) or 0)
                if owner_id:
                    _spawn_tracked_task(
                        _notify_admin_about_forward(
                            context, owner_id, forward_info),
                        label="forward-notify")
            except Exception as e:
                logger.debug("forward notify spawn: %s", e)
        if is_anonymous:
            await MessageHandlers._send_anonymous_warning(
                context, chat_id, violation_type, lang)
            return
        eff_user = update.effective_user
        first_name = (
            getattr(eff_user, 'first_name', None) if eff_user else None)
        user_name = escape(first_name or "User")

        # 🆕 v5.7.50 FIX-VIOLATION-COUNT: اجلب violation_count من DB
        # قبل _warn_branch و _penalty_branch. كان مفقوداً → NameError.
        violation_generation = None
        try:
            _stage_started = time.monotonic()
            violation_result = await DB.increment_violation_count(
                user_id, chat_id, return_generation=True)
            if (not isinstance(violation_result, tuple)
                    or len(violation_result) != 2):
                raise ValueError(
                    "increment_violation_count returned invalid snapshot")
            violation_count, violation_generation = violation_result
            _log_moderation_stage(
                "violation_count_db", _stage_started,
                chat_id, violation_type)
            if (isinstance(violation_count, bool)
                    or not isinstance(violation_count, int)
                    or violation_count < 1
                    or isinstance(violation_generation, bool)
                    or not isinstance(violation_generation, int)
                    or violation_generation < 1):
                raise ValueError(
                    "increment_violation_count returned invalid snapshot")
            logger.info(
                "MODERATION-STRIKE-RECORDED | chat=%s user=%s msg=%s "
                "violation=%s count=%s generation=%s threshold=%s",
                chat_id, user_id,
                getattr(message, "message_id", None), violation_type,
                violation_count, violation_generation,
                settings.get("violation_strikes")
                or settings.get("max_warnings") or 3,
            )
        except Exception as _vc_err:
            logger.error(
                "MODERATION-COUNT-FAILED | chat=%s user=%s violation=%s: %s",
                chat_id, user_id, violation_type, _vc_err)
            # The warning is still sent, but no penalty decision may use
            # a fabricated count when the durable counter is unavailable.
            violation_count = None

        # 🆕 v5.7.82 FIX: اجلب penalty_type و duration_seconds من DB
        # _resolve_penalty() لم يكن مستدعىً → penalty_type غير معرَّف
        # → NameError في _penalty_branch → العقوبة لا تُطبَّق أبداً
        try:
            _stage_started = time.monotonic()
            penalty_type, duration_seconds = await MessageHandlers._resolve_penalty(
                chat_id, violation_type, settings)
            _log_moderation_stage(
                "penalty_resolution_db", _stage_started,
                chat_id, violation_type)
            logger.info(
                "MODERATION-PENALTY-RESOLVED | chat=%s user=%s "
                "violation=%s penalty=%s duration=%s",
                chat_id, user_id, violation_type,
                penalty_type, duration_seconds,
            )
        except Exception as _rp_err:
            logger.warning("⚠️ _resolve_penalty failed: %s", _rp_err)
            # Configuration lookup failure is not equivalent to 'no penalty'.
            # Preserve the strike counter until the penalty setting is readable.
            penalty_type, duration_seconds = None, None

        # ═════════════════════════════════════════════════════════════
        # 🆕 v5.7.31 PERF-WARN-PARALLEL:
        #   _send_user_warning تستدعي sendMessage (200-500ms) ولا تعتمد
        #   على penalty_type/violation_count الناتجة عن apply_violation_penalty.
        #   بدل انتظارها تسلسلياً، نشغّلها بالتوازي مع فرع العقوبة عبر gather.
        #
        #   الفروع المستقلة:
        #     A. _send_user_warning(context, ..., violation_count)
        #        — sendMessage إلى chat. لا تُرجع قيمة يحتاجها باقي الكود.
        #     B. منطق العقوبة (reset_count لو لا penalty، أو apply_violation_penalty
        #        لو max_strikes وصل).
        #
        #   ضمانات:
        #     - violation_count متاح قبل الـ gather (من نتائج الـ gather السابق).
        #     - penalty_type و duration_seconds متاحان قبل الـ gather.
        #     - كل فرع محاط بـ try/except مستقل، فشل أحدهما لا يكسر الآخر.
        #     - في الـ fallback (استثناء في gather) نُنفّذ الـ warning تسلسلياً.
        # ═════════════════════════════════════════════════════════════
        async def _warn_branch():
            try:
                _stage_started = time.monotonic()
                await MessageHandlers._send_user_warning(
                    context, chat_id, user_name, violation_type, lang,
                    violation_count)
                _log_moderation_stage(
                    "telegram_warning", _stage_started,
                    chat_id, violation_type)
            except Exception as _we:
                logger.warning("⚠️ warn_branch failed: %s", _we)

        async def _penalty_branch(_allow_followup=True):
            nonlocal violation_count, violation_generation
            try:
                if violation_count is None:
                    logger.warning(
                        "MODERATION-PENALTY-SKIPPED-COUNT-UNAVAILABLE "
                        "| chat=%s user=%s violation=%s",
                        chat_id, user_id, violation_type)
                    return
                if duration_seconds is None:
                    logger.warning(
                        "⚠️ penalty resolution unavailable; preserving strikes "
                        "| chat=%s user=%s violation=%s",
                        chat_id, user_id, violation_type)
                    return
                if (not penalty_type
                        or str(penalty_type).strip().lower() == "none"):
                    try:
                        # No Telegram penalty was applied. Keep the legacy
                        # reset behavior, guarded by the exact counter snapshot.
                        _reset_done = await DB.reset_violation_count(
                            user_id, chat_id,
                            expected_count=violation_count,
                            expected_generation=violation_generation)
                        logger.info(
                            "MODERATION-PENALTY-NONE-RESET "
                            "| chat=%s user=%s violation=%s count=%s "
                            "generation=%s reset=%s",
                            chat_id, user_id, violation_type,
                            violation_count, violation_generation,
                            int(bool(_reset_done)))
                    except Exception:
                        logger.exception(
                            "MODERATION-PENALTY-NONE-RESET-FAILED "
                            "| chat=%s user=%s violation=%s count=%s generation=%s",
                            chat_id, user_id, violation_type,
                            violation_count, violation_generation)
                    return
                try:
                    max_strikes = int(
                        settings.get('violation_strikes')
                        or settings.get('max_warnings') or 3)
                except (TypeError, ValueError):
                    max_strikes = 3
                max_strikes = max(1, max_strikes)
                if violation_count < max_strikes:
                    return
                if violation_generation is None:
                    logger.warning(
                        "MODERATION-PENALTY-SKIPPED-GENERATION-UNAVAILABLE "
                        "| chat=%s user=%s violation=%s",
                        chat_id, user_id, violation_type)
                    return
                _stage_started = time.monotonic()
                try:
                    claimed = await DB.claim_violation_penalty(
                        user_id, chat_id,
                        expected_count=violation_count,
                        expected_generation=violation_generation,
                        threshold=max_strikes)
                except Exception as _claim_error:
                    logger.error(
                        "MODERATION-PENALTY-CLAIM-FAILED "
                        "| chat=%s user=%s violation=%s error=%s",
                        chat_id, user_id, violation_type, _claim_error)
                    return
                _log_moderation_stage(
                    "penalty_claim_db", _stage_started,
                    chat_id, violation_type)
                if not claimed and _allow_followup:
                    # Re-check once; never poll while a different cycle is active.
                    try:
                        _snapshot = await DB.get_violation_counter_snapshot(
                            user_id, chat_id)
                    except Exception as _snapshot_error:
                        logger.warning(
                            "MODERATION-PENALTY-CLAIM-RECHECK-FAILED "
                            "| chat=%s user=%s violation=%s error=%s",
                            chat_id, user_id, violation_type,
                            _snapshot_error)
                        _snapshot = None
                    if _snapshot:
                        _current_count, _current_generation, _claimed_cycle = _snapshot
                        _current_cycle = _current_generation - _current_count
                        if (_current_count >= max_strikes
                                and _claimed_cycle != _current_cycle):
                            try:
                                claimed = await DB.claim_violation_penalty(
                                    user_id, chat_id,
                                    expected_count=_current_count,
                                    expected_generation=_current_generation,
                                    threshold=max_strikes)
                            except Exception as _retry_claim_error:
                                logger.error(
                                    "MODERATION-PENALTY-CLAIM-RETRY-FAILED "
                                    "| chat=%s user=%s violation=%s error=%s",
                                    chat_id, user_id, violation_type,
                                    _retry_claim_error)
                            if claimed:
                                violation_count = _current_count
                                violation_generation = _current_generation
                                logger.info(
                                    "MODERATION-PENALTY-CLAIM-RETRIED "
                                    "| chat=%s user=%s violation=%s count=%s "
                                    "generation=%s cycle=%s",
                                    chat_id, user_id, violation_type,
                                    violation_count, violation_generation,
                                    _current_cycle)
                if not claimed:
                    logger.info(
                        "MODERATION-PENALTY-CLAIM-SKIPPED "
                        "| chat=%s user=%s violation=%s count=%s generation=%s",
                        chat_id, user_id, violation_type,
                        violation_count, violation_generation)
                    return
                _mute_baseline_expiry = None
                if str(penalty_type).strip().lower() == "mute":
                    try:
                        _mute_baseline_expiry = await _get_mute_expiry_snapshot(
                            context.bot, chat_id, user_id)
                    except asyncio.CancelledError:
                        # The Telegram penalty request has not started yet.
                        # Release this exact claim so a later handler can retry.
                        try:
                            _baseline_claim_released = (
                                await DB.release_violation_penalty(
                                    user_id, chat_id,
                                    expected_cycle_id=(
                                        violation_generation - violation_count)))
                        except Exception:
                            _baseline_claim_released = False
                            logger.exception(
                                "MODERATION-PENALTY-BASELINE-CANCEL-RELEASE-FAILED "
                                "| chat=%s user=%s violation=%s cycle=%s",
                                chat_id, user_id, violation_type,
                                violation_generation - violation_count)
                        logger.warning(
                            "MODERATION-PENALTY-BASELINE-CANCELLED "
                            "| chat=%s user=%s violation=%s claim_released=%s",
                            chat_id, user_id, violation_type,
                            int(bool(_baseline_claim_released)))
                        raise
                    except Exception as _baseline_error:
                        logger.warning(
                            "MODERATION-PENALTY-BASELINE-FAILED "
                            "| chat=%s user=%s violation=%s error=%s",
                            chat_id, user_id, violation_type, _baseline_error)

                async def _reconcile_ambiguous_mute() -> bool:
                    if (str(penalty_type).strip().lower() != "mute"
                            or _mute_baseline_expiry is None):
                        return False
                    try:
                        confirmed = await _verify_ambiguous_mute_outcome(
                            context.bot, chat_id, user_id, duration_seconds,
                            requested_at=_penalty_requested_at,
                            baseline_expiry=_mute_baseline_expiry)
                    except asyncio.CancelledError:
                        raise
                    except Exception as _verify_error:
                        logger.warning(
                            "MODERATION-PENALTY-VERIFY-FAILED "
                            "| chat=%s user=%s violation=%s error=%s",
                            chat_id, user_id, violation_type, _verify_error)
                        return False
                    if confirmed:
                        logger.warning(
                            "MODERATION-PENALTY-OUTCOME-RECONCILED "
                            "| chat=%s user=%s violation=%s penalty=mute "
                            "duration=%s source=get_chat_member",
                            chat_id, user_id, violation_type, duration_seconds)
                    return bool(confirmed)

                _stage_started = time.monotonic()
                _penalty_requested_at = time.time()
                try:
                    _success, _msg = await apply_violation_penalty(
                        update, context, chat_id, user_id,
                        violation_type, penalty_type, duration_seconds,
                        lang=lang)
                except asyncio.CancelledError:
                    # The request may have reached Telegram; retain the claim.
                    logger.warning(
                        "MODERATION-PENALTY-OUTCOME-UNCERTAIN "
                        "| chat=%s user=%s violation=%s reason=cancelled claim_retained=1",
                        chat_id, user_id, violation_type)
                    raise
                except Exception as _penalty_error:
                    from utils import PenaltyRejected
                    if isinstance(_penalty_error, PenaltyRejected):
                        try:
                            _released = await DB.release_violation_penalty(
                                user_id, chat_id,
                                expected_cycle_id=(
                                    violation_generation - violation_count))
                            logger.warning(
                                "MODERATION-PENALTY-REJECTED "
                                "| chat=%s user=%s violation=%s released=%s reason=%r",
                                chat_id, user_id, violation_type,
                                int(bool(_released)), str(_penalty_error)[:100])
                        except Exception:
                            logger.exception(
                                "MODERATION-PENALTY-REJECT-RELEASE-FAILED "
                                "| chat=%s user=%s violation=%s",
                                chat_id, user_id, violation_type)
                        return
                    # Only a read-only status check may reconcile an ambiguous
                    # mute. Other penalty types remain claimed and untouched.
                    if await _reconcile_ambiguous_mute():
                        _success = True
                        _msg = "تم التحقق من تطبيق الكتم بعد استجابة غير مؤكدة"
                    else:
                        logger.exception(
                            "MODERATION-PENALTY-OUTCOME-UNCERTAIN "
                            "| chat=%s user=%s violation=%s claim_retained=1",
                            chat_id, user_id, violation_type)
                        return
                _log_moderation_stage(
                    "apply_penalty", _stage_started,
                    chat_id, violation_type)
                if not _success:
                    # A false result is ambiguous. Verify mute state without
                    # issuing another Telegram penalty request.
                    if await _reconcile_ambiguous_mute():
                        _success = True
                        _msg = "تم التحقق من تطبيق الكتم بعد استجابة غير مؤكدة"
                    else:
                        logger.warning(
                            "MODERATION-PENALTY-OUTCOME-UNCERTAIN "
                            "| chat=%s user=%s violation=%s result=%r claim_retained=1",
                            chat_id, user_id, violation_type, _msg)
                        return
                logger.info(
                    "MODERATION-PENALTY-APPLIED "
                    "| chat=%s user=%s violation=%s penalty=%s "
                    "duration=%s count=%s threshold=%s cycle=%s",
                    chat_id, user_id, violation_type, penalty_type,
                    duration_seconds, violation_count, max_strikes,
                    violation_generation - violation_count)
                # 🆕 v5.7.31: إشعار log القناة (يستخدم _spawn_tracked_task
                # داخلياً عبر _dispatch_log → غير معطّل).
                try:
                    target_first = ""
                    target_username = None
                    if update.effective_user:
                        target_first = (
                            update.effective_user.first_name or "")
                        target_username = (
                            update.effective_user.username)
                    await _notify_group_log_penalty(
                        context, chat_id=chat_id,
                        target_user_id=user_id,
                        target_first_name=target_first,
                        target_username=target_username,
                        penalty_type=penalty_type,
                        duration_seconds=duration_seconds,
                        source="auto", violation_type=violation_type)
                except Exception:
                    pass
                # 🆕 v5.7.31 PERF-PENALTY-MSG-BG:
                #   رسالة "🚨 violation_penalty_applied" هي sendMessage
                #   (200-500ms) لا يحتاجها handler للمتابعة. نشغّلها في
                #   الخلفية + reset_violation_count بالتوازي.
                async def _send_penalty_msg_and_reset():
                    nonlocal violation_count, violation_generation
                    try:
                        _msg_prefix = await _trans(
                            'violation_penalty_applied', lang,
                            "🚨 {msg}")
                        _sent = await safe_send(
                            context.bot, chat_id,
                            _fmt(_msg_prefix, msg=_msg),
                            parse_mode='HTML')
                        if (_sent is not None
                                and getattr(_sent, 'message_id', None)):
                            _spawn_delete_after_delay(
                                context.bot, chat_id, _sent.message_id,
                                PENALTY_MESSAGE_DELETE_DELAY,
                                context=context)
                    except Exception:
                        pass
                    # Retry only the idempotent database completion. Never
                    # call Telegram again here: the external penalty already
                    # succeeded, and an ambiguous DB response must not cause
                    # a duplicate mute/ban/kick.
                    for _complete_attempt in range(3):
                        try:
                            completed = await DB.complete_violation_penalty(
                                user_id, chat_id,
                                expected_cycle_id=(
                                    violation_generation - violation_count),
                                threshold=max_strikes)
                        except Exception as _complete_error:
                            if _complete_attempt < 2:
                                _retry_delay = 0.25 * (_complete_attempt + 1)
                                logger.warning(
                                    "MODERATION-PENALTY-COMPLETE-RETRY "
                                    "| chat=%s user=%s violation=%s cycle=%s "
                                    "attempt=%s delay=%.2fs error=%s",
                                    chat_id, user_id, violation_type,
                                    violation_generation - violation_count,
                                    _complete_attempt + 1, _retry_delay,
                                    _complete_error)
                                await asyncio.sleep(_retry_delay)
                                continue
                            logger.exception(
                                "MODERATION-PENALTY-COMPLETE-FAILED "
                                "| chat=%s user=%s violation=%s cycle=%s threshold=%s",
                                chat_id, user_id, violation_type,
                                violation_generation - violation_count,
                                max_strikes,
                            )
                            break
                        if completed:
                            _completed_cycle = violation_generation - violation_count
                            logger.info(
                                "MODERATION-PENALTY-COMPLETE-SUCCEEDED "
                                "| chat=%s user=%s violation=%s cycle=%s threshold=%s",
                                chat_id, user_id, violation_type,
                                _completed_cycle, max_strikes)
                            # Preserve later strikes and immediately queue the next
                            # threshold cycle after the durable completion succeeds.
                            try:
                                _next_snapshot = await DB.get_violation_counter_snapshot(
                                    user_id, chat_id)
                                if _next_snapshot:
                                    (_next_count, _next_generation,
                                     _next_claimed_cycle) = _next_snapshot
                                    _next_cycle = _next_generation - _next_count
                                    if (_next_count >= max_strikes
                                            and _next_claimed_cycle != _next_cycle):
                                        violation_count = _next_count
                                        violation_generation = _next_generation
                                        logger.info(
                                            "MODERATION-PENALTY-NEXT-CYCLE-READY "
                                            "| chat=%s user=%s violation=%s "
                                            "count=%s generation=%s cycle=%s",
                                            chat_id, user_id, violation_type,
                                            _next_count, _next_generation,
                                            _next_cycle)
                                        _spawn_tracked_task(
                                            _penalty_branch(_allow_followup=False),
                                            label="penalty-next-cycle")
                            except Exception as _next_cycle_error:
                                logger.warning(
                                    "MODERATION-PENALTY-NEXT-CYCLE-CHECK-FAILED "
                                    "| chat=%s user=%s violation=%s error=%s",
                                    chat_id, user_id, violation_type,
                                    _next_cycle_error)
                        else:
                            logger.warning(
                                "MODERATION-PENALTY-COMPLETE-SKIPPED "
                                "| chat=%s user=%s violation=%s cycle=%s threshold=%s",
                                chat_id, user_id, violation_type,
                                violation_generation - violation_count,
                                max_strikes)
                        break
                _spawn_tracked_task(
                    _send_penalty_msg_and_reset(),
                    label="penalty-msg-bg")
            except Exception as _pe:
                logger.exception(
                    "MODERATION-PENALTY-BRANCH-FAILED "
                    "| chat=%s user=%s violation=%s error=%s",
                    chat_id, user_id, violation_type, _pe)

        try:
            await asyncio.gather(
                _warn_branch(),
                _penalty_branch(),
                return_exceptions=False,
            )
        except Exception as _g_e:
            # 🛡️ fallback: شغّل warning تسلسلياً لو gather فشل كلياً.
            logger.warning(
                "⚠️ delete_and_warn parallel gather failed: %s — "
                "fallback sequential", str(_g_e)[:80])
            try:
                await MessageHandlers._send_user_warning(
                    context, chat_id, user_name, violation_type, lang,
                    violation_count)
            except Exception:
                pass

    @staticmethod
    async def _process_auto_reply(
        update, context, chat_id, text, user_id=None,
        preloaded_ars=None,
    ):
        """
        v7.18.55 FIX-AUTOREPLY-ASYNCRUN (CRITICAL):
            v7.18.54 استخدمت `asyncio.run()` داخل `to_thread` — خطأ.
            asyncpg (async) → `await` مباشر + wait_for (يلغي فعلياً).
            psycopg2 (sync) → `asyncio.to_thread` آمن.
        """
        def _log_stage(stage, started):
            elapsed_ms = (time.monotonic() - started) * 1000
            if elapsed_ms >= 500:
                logger.warning(
                    "⏱️ AUTO-REPLY-STAGE %s=%.0fms | chat=%s",
                    stage, elapsed_ms, chat_id)

        try:
            _stage_t0 = time.monotonic()
            if preloaded_ars is not None:
                ars = preloaded_ars
            else:
                ars = await get_auto_reply_settings_cached(chat_id)
            _log_stage("settings", _stage_t0)
            if not _as_bool(ars.get('enabled', False), False):
                logger.debug("auto_reply disabled for chat=%s", chat_id)
                return False
            if _as_bool(ars.get('ignore_bots', True), True):
                eff_user = getattr(update, 'effective_user', None)
                if eff_user and getattr(eff_user, 'is_bot', False):
                    return False
            if _as_bool(ars.get('only_admins', False), False):
                if not await is_authorized_in_group(
                        context.bot, chat_id, user_id or 0):
                    return False

            reply = None
            _stage_t0 = time.monotonic()
            try:
                _get_reply_fn = getattr(DB, 'get_auto_reply', None)
                if not callable(_get_reply_fn):
                    raise AttributeError(
                        "DB.get_auto_reply غير موجود")

                if inspect.iscoroutinefunction(_get_reply_fn):
                    reply = await asyncio.wait_for(
                        _get_reply_fn(text, chat_id),
                        timeout=_AUTOREPLY_DB_TIMEOUT_SEC,
                    )
                else:
                    reply = await asyncio.wait_for(
                        asyncio.to_thread(
                            _get_reply_fn, text, chat_id),
                        timeout=_AUTOREPLY_DB_TIMEOUT_SEC,
                    )
            except asyncio.TimeoutError:
                logger.warning(
                    "⏱️ AUTO-REPLY-DB-TIMEOUT | chat=%s >%.1fs",
                    chat_id, _AUTOREPLY_DB_TIMEOUT_SEC)
            except asyncio.CancelledError:
                raise
            except Exception as _e:
                logger.debug("DB.get_auto_reply: %s", _e)
            finally:
                _log_stage("database_lookup", _stage_t0)

            if reply:
                reply_text = reply.get('reply', '') or ''
                if reply_text:
                    _stage_t0 = time.monotonic()
                    await safe_send(context.bot, chat_id, reply_text)
                    _log_stage("telegram_send", _stage_t0)
                    logger.info(
                        "💬 AUTO-REPLY sent | chat=%s trigger=%r",
                        chat_id, text[:40])
                _stage_t0 = time.monotonic()
                await _increment_usage_async(chat_id, text)
                _log_stage("usage_update", _stage_t0)
                return True

            file_reply = None
            _stage_t0 = time.monotonic()
            try:
                file_reply = await asyncio.wait_for(
                    asyncio.to_thread(get_reply_from_file, text),
                    timeout=_AUTOREPLY_FILE_TIMEOUT_SEC,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "⏱️ AUTO-REPLY-FILE-TIMEOUT | chat=%s >%.1fs",
                    chat_id, _AUTOREPLY_FILE_TIMEOUT_SEC)
            except asyncio.CancelledError:
                raise
            except Exception as _e:
                logger.debug("get_reply_from_file: %s", _e)
            finally:
                _log_stage("file_lookup", _stage_t0)

            if file_reply:
                _stage_t0 = time.monotonic()
                await safe_send(context.bot, chat_id, file_reply)
                _log_stage("telegram_send", _stage_t0)
                logger.info(
                    "💬 FILE-REPLY sent | chat=%s trigger=%r",
                    chat_id, text[:40])
                try:
                    _stage_t0 = time.monotonic()
                    await _increment_usage_async(chat_id, text)
                    _log_stage("usage_update", _stage_t0)
                except Exception:
                    pass
                return True
            return False
        except Exception as e:
            logger.error("❌ auto_reply: %s", e)
            return False

    @staticmethod
    async def _handle_wait_channel_text(update, context, state=None):
        """v7.18.21 FIX-ROUTE-2: معالجة إدخال معرف القناة النشطة."""
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message or not message.text:
            return
        lang = await _ensure_lang(update, context)
        raw = message.text.strip()

        valid, err_reason = _parse_channel_ref(raw)
        if not valid:
            msg = await _trans(
                'channel_invalid_ref', lang,
                "❌ صيغة معرف القناة غير صحيحة.\n"
                "استخدم: <code>@username</code> أو "
                "<code>-100xxxxxxxxx</code>\n"
                "أو رابطاً: <code>https://t.me/username</code>")
            try:
                await safe_send(
                    context.bot, user_id, msg, parse_mode='HTML')
            except Exception:
                pass
            logger.warning(
                "⚠️ WAIT_CHANNEL: صيغة خاطئة | user=%s raw=%r reason=%s",
                user_id, raw[:40], err_reason)
            return

        processed = False
        for mod_name in (
            "handlers.handlers_command", "handlers_command",
            "handlers.command", "command",
            ".handlers_command", ".command",
            "commands", "handlers.commands",
        ):
            try:
                if mod_name.startswith("."):
                    mod = import_module(
                        mod_name, package=__package__ or None)
                else:
                    mod = import_module(mod_name)
            except ImportError:
                continue
            cls = getattr(mod, "CommandHandlers", None)
            if cls is None:
                continue
            for method_name in (
                "handle_channel_input",
                "process_channel_ref",
                "handle_wait_channel",
                "handle_add_channel",
            ):
                method = getattr(cls, method_name, None)
                if not callable(method):
                    continue
                try:
                    await method(update, context, raw)
                    logger.info(
                        "✅ WAIT_CHANNEL: %s.%s نجح (user=%s)",
                        mod_name, method_name, user_id)
                    processed = True
                    break
                except Exception as _me:
                    logger.debug(
                        "WAIT_CHANNEL %s.%s: %s",
                        mod_name, method_name, _me)
            if processed:
                break

        if not processed:
            for mod_name in (
                "handlers.handlers_command", "handlers_command",
                "handlers.command", "command",
                ".handlers_command", ".command",
            ):
                try:
                    if mod_name.startswith("."):
                        mod = import_module(
                            mod_name, package=__package__ or None)
                    else:
                        mod = import_module(mod_name)
                except ImportError:
                    continue
                cls = getattr(mod, "CommandHandlers", None)
                if cls is None:
                    continue
                fb = getattr(cls, "handle_text", None)
                if not callable(fb):
                    continue
                try:
                    await fb(update, context)
                    processed = True
                    logger.info(
                        "✅ WAIT_CHANNEL: fallback handle_text نجح "
                        "(mod=%s, user=%s)", mod_name, user_id)
                    break
                except Exception as _fe:
                    logger.warning(
                        "⚠️ WAIT_CHANNEL fallback %s.handle_text: %s",
                        mod_name, _fe)

        if not processed:
            logger.error(
                "🚨 WAIT_CHANNEL: لا يوجد معالج متاح | "
                "user=%s raw=%r", user_id, raw[:40])
            try:
                msg = await _trans(
                    "channel_processing_failed", lang,
                    "❌ تعذّر معالجة معرف القناة.\n"
                    "استخدم /cancel ثم أعد المحاولة.")
                await safe_send(context.bot, user_id, msg)
            except Exception:
                pass

    @staticmethod
    async def _handle_wait_log_ch_text(update, context, state=None):
        """v7.18.47 FIX-LOGCH-KEY: معالجة إدخال معرف قناة السجل."""
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message or not message.text:
            return

        lang = await _ensure_lang(update, context)

        if not _is_dev_user(user_id):
            logger.warning(
                "🚫 WAIT_LOG_CH: مستخدم غير مطوّر حاول "
                "تعيين قناة سجل | user=%s", user_id)
            try:
                StateManager.clear(user_id)
            except Exception:
                pass
            try:
                context.user_data.pop('awaiting_log_channel_for', None)
            except Exception:
                pass
            try:
                msg = await _trans(
                    'unauthorized', lang,
                    "❌ صلاحيات غير كافية.")
                await safe_send(context.bot, user_id, msg)
            except Exception:
                pass
            return

        raw = message.text.strip()

        valid, err_reason = _parse_channel_ref(raw)
        if not valid:
            msg = await _trans(
                'log_channel_invalid_ref', lang,
                "❌ صيغة معرف قناة السجل غير صحيحة.\n\n"
                "✅ <b>الصيغ المدعومة:</b>\n"
                "• <code>@username</code> (قناة عامة)\n"
                "• <code>-100xxxxxxxxx</code> (رقم القناة)\n"
                "• <code>https://t.me/username</code>\n"
                "• <code>t.me/username</code>\n\n"
                "💡 أعد الإدخال أو استخدم /cancel للإلغاء.")
            try:
                await safe_send(
                    context.bot, user_id, msg, parse_mode='HTML')
            except Exception:
                pass
            logger.warning(
                "⚠️ WAIT_LOG_CH: صيغة خاطئة | user=%s raw=%r reason=%s",
                user_id, raw[:40], err_reason)
            return

        numeric_id: Optional[int] = None
        title_for_display: str = ""
        cleaned = raw.strip()
        if cleaned.startswith('@'):
            cleaned = cleaned[1:]

        if cleaned.lstrip('-').isdigit():
            try:
                numeric_id = int(cleaned)
                title_for_display = str(numeric_id)
            except (ValueError, TypeError):
                numeric_id = None

        if numeric_id is None:
            username_to_resolve = None
            if cleaned.startswith(('https://', 'http://')):
                try:
                    parsed = urlparse(cleaned)
                    path = (parsed.path or '').lstrip('/')
                    if path and not path.startswith(('+', 'joinchat/')):
                        username_to_resolve = path.split('/')[0]
                except Exception:
                    pass
            elif re.match(r'^[a-zA-Z][a-zA-Z0-9_]{3,31}$', cleaned):
                username_to_resolve = cleaned
            else:
                username_to_resolve = _extract_username_from_schemeless_url(
                    raw)

            if username_to_resolve:
                try:
                    chat_obj = await asyncio.wait_for(
                        context.bot.get_chat(f"@{username_to_resolve}"),
                        timeout=10.0)
                    if chat_obj is not None:
                        cid = getattr(chat_obj, 'id', None)
                        if cid is not None:
                            numeric_id = int(cid)
                            title_for_display = (
                                getattr(chat_obj, 'title', None)
                                or f"@{username_to_resolve}")
                except asyncio.TimeoutError:
                    logger.warning(
                        "WAIT_LOG_CH: resolve timeout | @%s",
                        username_to_resolve)
                except Exception as e:
                    logger.warning(
                        "WAIT_LOG_CH: resolve @%s فشل: %s",
                        username_to_resolve, e)

        if numeric_id is None:
            logger.error(
                "❌ WAIT_LOG_CH: فشل استخراج chat_id رقمي | "
                "user=%s raw=%r", user_id, raw[:60])
            err_tmpl = await _trans(
                'log_channel_resolve_failed', lang,
                "❌ تعذّر الوصول إلى القناة.\n\n"
                "تأكد أن:\n"
                "• القناة <b>عامة</b> (لها @username)، أو\n"
                "• البوت عضو في القناة، أو\n"
                "• أرسل <b>المعرّف الرقمي</b> مباشرة "
                "(مثل <code>-1001234567890</code>).")
            try:
                await safe_send(
                    context.bot, user_id, err_tmpl,
                    parse_mode='HTML')
            except Exception:
                pass
            return

        try:
            verify_ok, verify_reason = await _verify_bot_in_log_channel(
                context, numeric_id)
            if not verify_ok:
                err_text = _verify_bot_in_log_channel_error_text(
                    verify_reason)
                logger.warning(
                    "❌ WAIT_LOG_CH: فشل تحقق العضوية | "
                    "user=%s raw=%r id=%s reason=%s",
                    user_id, raw[:60], numeric_id, verify_reason)
                try:
                    extra = (
                        "\n\n💡 <b>الحل:</b>\n"
                        "• ارفع البوت <b>مشرفاً</b> في القناة، أو\n"
                        "• امنحه صلاحية <code>can_post_messages</code>، "
                        "ثم أعد المحاولة."
                    )
                    await safe_send(
                        context.bot, user_id,
                        err_text + extra, parse_mode='HTML')
                except Exception:
                    pass
                return
            logger.info(
                "✅ WAIT_LOG_CH: تحقق العضوية نجح | "
                "user=%s id=%s", user_id, numeric_id)
        except Exception as _ve:
            logger.warning(
                "⚠️ WAIT_LOG_CH: _verify_bot_in_log_channel استثناء "
                "غير متوقّع — نكمل (fail-open) | user=%s id=%s err=%s",
                user_id, numeric_id, _ve)

        saved_ok = False
        saved_error = None
        value_to_save = str(numeric_id)

        try:
            setter = getattr(DB, 'set_log_channel', None)
            if callable(setter):
                try:
                    result = setter(numeric_id)
                    if asyncio.iscoroutine(result):
                        result = await result
                    if result is False:
                        saved_error = "set_log_channel أعاد False"
                    else:
                        saved_ok = True
                        logger.info(
                            "✅ WAIT_LOG_CH: DB.set_log_channel(%s) نجح",
                            numeric_id)
                except Exception as _e1:
                    saved_error = str(_e1)[:120]
                    logger.warning(
                        "WAIT_LOG_CH: DB.set_log_channel(%s) فشل: %s — "
                        "محاولة set_setting",
                        numeric_id, _e1)
        except Exception as _e1a:
            saved_error = str(_e1a)[:120]
            logger.warning(
                "WAIT_LOG_CH: الوصول لـ DB.set_log_channel فشل: %s",
                _e1a)

        if not saved_ok:
            try:
                setter = getattr(DB, 'set_setting', None)
                if callable(setter):
                    try:
                        result = setter('log_channel_id', value_to_save)
                        if asyncio.iscoroutine(result):
                            result = await result
                        if result is False:
                            saved_error = "set_setting أعاد False"
                        else:
                            saved_ok = True
                            logger.info(
                                "✅ WAIT_LOG_CH: set_setting("
                                "'log_channel_id', %s) نجح",
                                value_to_save)
                    except Exception as _e2:
                        saved_error = saved_error or str(_e2)[:120]
                        logger.warning(
                            "WAIT_LOG_CH: set_setting('log_channel_id', "
                            "%s) فشل: %s", value_to_save, _e2)
            except Exception as _e2a:
                saved_error = saved_error or str(_e2a)[:120]
                logger.warning(
                    "WAIT_LOG_CH: الوصول لـ set_setting فشل: %s", _e2a)

        if not saved_ok:
            try:
                if _db_is_mysql():
                    _ok_mysql = False
                    try:
                        await DB.execute(
                            "INSERT INTO settings (key, value) "
                            "VALUES (?, ?) AS new "
                            "ON DUPLICATE KEY UPDATE "
                            "value = new.value",
                            ('log_channel_id', value_to_save))
                        _ok_mysql = True
                    except Exception as _mysql_new_err:
                        logger.debug(
                            "MySQL modern UPSERT failed: %s — "
                            "trying legacy VALUES()",
                            _mysql_new_err)
                    if not _ok_mysql:
                        await DB.execute(
                            "INSERT INTO settings (key, value) "
                            "VALUES (?, ?) "
                            "ON DUPLICATE KEY UPDATE "
                            "value = VALUES(value)",
                            ('log_channel_id', value_to_save))
                elif _db_is_pg():
                    _ph = _ph_list(2)
                    await DB.execute(
                        "INSERT INTO settings (key, value) "
                        "VALUES ({}) "
                        "ON CONFLICT (key) DO UPDATE "
                        "SET value = EXCLUDED.value".format(_ph),
                        ('log_channel_id', value_to_save))
                else:
                    await DB.execute(
                        "INSERT INTO settings (key, value) "
                        "VALUES (?, ?) "
                        "ON CONFLICT (key) DO UPDATE "
                        "SET value = EXCLUDED.value",
                        ('log_channel_id', value_to_save))
                saved_ok = True
                logger.info(
                    "✅ WAIT_LOG_CH: SQL fallback على 'log_channel_id' نجح")
            except Exception as _e3:
                saved_error = saved_error or str(_e3)[:120]
                logger.error(
                    "WAIT_LOG_CH: SQL fallback فشل: %s", _e3)

        if saved_ok:
            for _legacy_key in ('global_log_channel', 'log_channel'):
                try:
                    await DB.execute(
                        "DELETE FROM settings WHERE key = ?",
                        (_legacy_key,))
                    logger.debug(
                        "🧹 WAIT_LOG_CH: حذف المفتاح القديم '%s'",
                        _legacy_key)
                except Exception as _e4:
                    logger.debug(
                        "WAIT_LOG_CH: حذف '%s' فشل: %s",
                        _legacy_key, _e4)

        if saved_ok:
            try:
                _invalidate_group_log_cache(None)
            except Exception:
                pass
            try:
                _invalidate_dev_log_cache()
            except Exception:
                pass
            try:
                store = getattr(internal_cache, '_store', None)
                if store is None:
                    store = getattr(internal_cache, '_cache', None)
                if store is not None:
                    keys_to_clear = [
                        k for k in list(store.keys())
                        if str(k).startswith('log_ch_menu_')
                    ]
                    for k in keys_to_clear:
                        try:
                            await internal_cache.invalidate(k)
                        except Exception:
                            pass
            except Exception as _ie:
                logger.debug(
                    "WAIT_LOG_CH: invalidate menus: %s", _ie)
            try:
                if hasattr(settings_cache, 'invalidate_bot_settings'):
                    r = settings_cache.invalidate_bot_settings(
                        'log_channel_id')
                    if asyncio.iscoroutine(r):
                        await r
            except Exception as _se:
                logger.debug(
                    "WAIT_LOG_CH: invalidate settings cache: %s", _se)

        try:
            StateManager.clear(user_id)
        except Exception:
            pass
        for _k in (
            'awaiting_log_channel_for',
            'log_channel_id',
            'log_group_id',
        ):
            try:
                context.user_data.pop(_k, None)
            except Exception:
                pass

        if saved_ok:
            try:
                tmpl = await _trans(
                    'log_channel_set_success', lang,
                    "✅ تم تعيين قناة السجل:\n<code>{ch}</code>\n\n"
                    "📌 ستستقبل أحداث الحماية والتنبيهات هنا.")
                try:
                    if (title_for_display
                            and title_for_display != str(numeric_id)):
                        display = (
                            f"{escape(str(title_for_display))} — "
                            f"{numeric_id}")
                    else:
                        display = f"{numeric_id}"
                    msg = tmpl.format(ch=display)
                except (KeyError, IndexError):
                    msg = tmpl
                await safe_send(
                    context.bot, user_id, msg, parse_mode='HTML')
            except Exception as _se:
                logger.debug(
                    "WAIT_LOG_CH: send ack فشل: %s", _se)
            logger.info(
                "✅ WAIT_LOG_CH: قناة السجل عُيّنت | "
                "user=%s raw=%r → id=%s (key=log_channel_id)",
                user_id, raw[:60], numeric_id)
        else:
            try:
                msg = await _trans(
                    'log_channel_set_failed', lang,
                    "❌ فشل حفظ قناة السجل. حاول مجدداً أو "
                    "راجع سجلات البوت.")
                if saved_error:
                    msg += f"\n\n<code>{escape(saved_error)}</code>"
                await safe_send(
                    context.bot, user_id, msg, parse_mode='HTML')
            except Exception:
                pass
            logger.error(
                "❌ WAIT_LOG_CH: فشل الحفظ | user=%s raw=%r "
                "id=%s err=%s",
                user_id, raw[:60], numeric_id, saved_error or '—')

    @staticmethod
    async def _handle_adding_posts_text(update, context, state=None):
        """v7.18.28 FIX-ADDING-1: حفظ منشور في القناة النشطة."""
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message:
            return

        try:
            active_db_id = await DB.fetchval(
                "SELECT active_channel FROM users WHERE user_id = ?",
                (user_id,), default=None)
        except Exception as e:
            logger.error(
                "_handle_adding_posts: fetch active: %s", e)
            active_db_id = None

        if not active_db_id:
            try:
                await safe_send(
                    context.bot, user_id,
                    "⚠️ <b>لا توجد قناة نشطة</b>\n\n"
                    "اختر قناة أولاً من قائمة قنواتك.",
                    parse_mode='HTML')
            except Exception:
                pass
            try:
                StateManager.clear(user_id)
            except Exception:
                pass
            return

        text = message.text or message.caption or ""
        media_type = None
        file_id = None

        try:
            if message.photo:
                media_type = "photo"
                file_id = message.photo[-1].file_id
            elif message.video:
                media_type = "video"
                file_id = message.video.file_id
            elif message.document:
                media_type = "document"
                file_id = message.document.file_id
            elif message.voice:
                media_type = "voice"
                file_id = message.voice.file_id
            elif message.audio:
                media_type = "audio"
                file_id = message.audio.file_id
            elif message.animation:
                media_type = "animation"
                file_id = message.animation.file_id
            elif message.video_note:
                media_type = "video_note"
                file_id = message.video_note.file_id
            elif message.sticker:
                media_type = "sticker"
                file_id = message.sticker.file_id
        except Exception as _me:
            logger.warning(
                "_handle_adding_posts: media extraction: %s", _me)

        if not text and not file_id:
            try:
                await safe_send(
                    context.bot, user_id,
                    "⚠️ الرسالة فارغة (لا نص ولا وسائط).")
            except Exception:
                pass
            return

        try:
            add_post_fn = getattr(DB, "add_post", None)
            if not callable(add_post_fn):
                logger.error(
                    "❌ DB.add_post غير موجود — "
                    "تحقق من database_channels_posts v7.5.28+")
                try:
                    await safe_send(
                        context.bot, user_id,
                        "❌ خدمة إضافة المنشورات غير متوفرة حالياً.")
                except Exception:
                    pass
                return

            post_id = await add_post_fn(
                user_id=user_id,
                channel_db_id=active_db_id,
                text=text,
                media_type=media_type,
                media_file_id=file_id,
            )
        except Exception as e:
            logger.error(
                "_handle_adding_posts: add_post: %s", e, exc_info=True)
            try:
                await safe_send(
                    context.bot, user_id,
                    "❌ فشل حفظ المنشور. حاول لاحقاً.")
            except Exception:
                pass
            return

        if post_id:
            try:
                media_info = ""
                if media_type:
                    media_info = f"\n📎 النوع: <b>{media_type}</b>"
                await safe_send(
                    context.bot, user_id,
                    f"✅ <b>تم حفظ المنشور #{post_id}</b>"
                    f"{media_info}\n\n"
                    f"💡 أرسل منشوراً آخر أو اضغط 🏠 للقائمة.",
                    parse_mode='HTML')
            except Exception:
                pass
            logger.info(
                "✅ ADDING_POSTS: post_id=%s user=%s ch=%s media=%s",
                post_id, user_id, active_db_id, media_type or "text")
        else:
            try:
                await safe_send(
                    context.bot, user_id,
                    "⚠️ لم يُحفظ المنشور "
                    "(ربما مكرر أو وصلت للحد الأقصى).",
                    parse_mode='HTML')
            except Exception:
                pass
            logger.debug(
                "⚠️ ADDING_POSTS: فشل (None) — user=%s ch=%s",
                user_id, active_db_id)

    @staticmethod
    async def _handle_support_mode_text(update, context, state=None):
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message:
            return

        lang = await _ensure_lang(update, context)

        text = (message.text or message.caption or "").strip()
        first_name = ""
        username = None
        try:
            if update.effective_user:
                first_name = update.effective_user.first_name or ""
                username = update.effective_user.username
        except Exception:
            pass
        first_name = first_name or "User"

        media_type = None
        try:
            if message.photo:
                media_type = "photo"
            elif message.video:
                media_type = "video"
            elif message.document:
                media_type = "document"
            elif message.voice:
                media_type = "voice"
            elif message.audio:
                media_type = "audio"
            elif message.animation:
                media_type = "animation"
            elif message.video_note:
                media_type = "video_note"
            elif message.sticker:
                media_type = "sticker"
        except Exception:
            media_type = None

        if not text and not media_type:
            try:
                await safe_send(
                    context.bot, user_id,
                    "⚠️ الرسالة فارغة — أرسل وصف مشكلتك نصياً.")
            except Exception:
                pass
            return

        if not text and media_type:
            text = f"[{media_type} بدون وصف]"

        if len(text) > 4000:
            text = text[:4000] + "…"

        ticket_id = None
        ticket_error = None

        try:
            create_fn = getattr(DB, "create_support_ticket", None)
            if callable(create_fn):
                result = create_fn(
                    user_id=user_id,
                    message=text,
                    media_type=media_type,
                )
                if asyncio.iscoroutine(result):
                    result = await result
                if isinstance(result, dict):
                    ticket_id = result.get("id") or result.get("ticket_id")
                elif isinstance(result, bool):
                    ticket_id = None
                elif isinstance(result, int):
                    ticket_id = result
                elif result:
                    ticket_id = result
        except Exception as e:
            ticket_error = str(e)[:120]
            logger.debug(
                "_handle_support_mode: create_support_ticket: %s", e)

        if ticket_id is None:
            try:
                add_fn = getattr(DB, "add_support_ticket", None)
                if callable(add_fn):
                    result = add_fn(
                        user_id=user_id,
                        message=text,
                        media_type=media_type,
                    )
                    if asyncio.iscoroutine(result):
                        result = await result
                    if isinstance(result, dict):
                        ticket_id = (
                            result.get("id") or result.get("ticket_id"))
                    elif isinstance(result, bool):
                        ticket_id = None
                    elif isinstance(result, int):
                        ticket_id = result
                    elif result:
                        ticket_id = result
            except Exception as e:
                ticket_error = ticket_error or str(e)[:120]
                logger.debug(
                    "_handle_support_mode: add_support_ticket: %s", e)

        if ticket_id is None:
            try:
                insert_fn = getattr(DB, "execute", None)
                fetchone_fn = getattr(DB, "fetchone", None)
                fetchval_fn = getattr(DB, "fetchval", None)

                if callable(insert_fn):
                    _is_pg = _db_is_pg()
                    _is_mysql = _db_is_mysql()

                    now_str = _utc_now_iso()

                    if _is_pg and callable(fetchone_fn):
                        sql_pg = (
                            "INSERT INTO support_tickets "
                            "(user_id, message, media_type, created_at) "
                            "VALUES ({}) RETURNING id".format(_ph_list(4)))
                        res = fetchone_fn(
                            sql_pg,
                            (user_id, text, media_type, now_str))
                        if asyncio.iscoroutine(res):
                            res = await res
                        if isinstance(res, dict):
                            lid = res.get("id")
                        elif isinstance(res, (tuple, list)) and res:
                            lid = res[0]
                        else:
                            lid = None
                        if lid:
                            try:
                                ticket_id = int(lid)
                            except (TypeError, ValueError):
                                ticket_id = None
                    else:
                        sql = (
                            "INSERT INTO support_tickets "
                            "(user_id, message, media_type, created_at) "
                            "VALUES (?, ?, ?, ?)")
                        res = insert_fn(
                            sql, (user_id, text, media_type, now_str))
                        if asyncio.iscoroutine(res):
                            res = await res

                        if callable(fetchval_fn):
                            if _is_mysql:
                                lid = fetchval_fn(
                                    "SELECT LAST_INSERT_ID()")
                            else:
                                lid = fetchval_fn(
                                    "SELECT last_insert_rowid()")
                            if asyncio.iscoroutine(lid):
                                lid = await lid
                            if lid:
                                try:
                                    ticket_id = int(lid)
                                except (TypeError, ValueError):
                                    ticket_id = None
            except Exception as e:
                logger.debug(
                    "_handle_support_mode: raw insert outer: %s", e)

        try:
            owner_id = int(getattr(CONFIG, 'PRIMARY_OWNER_ID', 0) or 0)
            if owner_id and owner_id != user_id:
                user_display = escape(first_name)
                if username:
                    user_lnk = (
                        f"<a href='tg://user?id={user_id}'>"
                        f"{user_display}</a> (@{escape(username)})")
                else:
                    user_lnk = (
                        f"<a href='tg://user?id={user_id}'>"
                        f"{user_display}</a>")
                lines = [
                    "🆘 <b>رسالة دعم فني جديدة</b>",
                    "━━━━━━━━━━━━━━━━━━━━",
                    f"👤 من: {user_lnk}",
                    f"🆔 المعرّف: <code>{user_id}</code>",
                ]
                if ticket_id is not None:
                    lines.append(
                        f"🎫 التذكرة: <code>#{ticket_id}</code>")
                else:
                    lines.append(
                        "🎫 التذكرة: <i>غير مُسجّلة في DB</i>")
                if media_type:
                    lines.append(f"📎 الوسائط: <b>{media_type}</b>")
                lines.append("")
                lines.append("📝 <b>النص:</b>")
                lines.append(f"<i>{escape(text)}</i>")
                lines.append("")
                try:
                    now_str_log = TimeUtils.mecca_now().strftime(
                        '%Y-%m-%d %H:%M:%S')
                except Exception:
                    now_str_log = _utc_now_str()
                lines.append(f"🕐 {now_str_log}")
                if ticket_error:
                    lines.append(
                        f"⚠️ <code>{escape(ticket_error)}</code>")
                await safe_send(
                    context.bot, owner_id,
                    "\n".join(lines),
                    parse_mode='HTML')
        except Exception as e:
            logger.warning(
                "_handle_support_mode: notify owner: %s", e)

        try:
            dev_log_text = (
                f"🆘 <b>Support ticket</b>\n"
                f"👤 <code>{user_id}</code>\n"
                f"🎫 <code>#{ticket_id if ticket_id else 'N/A'}</code>\n"
                f"📝 {escape(text[:200])}")
            await _notify_dev_log(context, dev_log_text)
        except Exception:
            pass

        try:
            if ticket_id is not None:
                reply_msg = (
                    f"✅ <b>تم استلام رسالتك</b>\n"
                    f"🎫 رقم التذكرة: <code>#{ticket_id}</code>\n\n"
                    f"سيتم الرد عليك في أقرب وقت.\n"
                    f"💡 استخدم /cancel للخروج من وضع الدعم.")
            else:
                reply_msg = (
                    f"✅ <b>تم استلام رسالتك</b>\n\n"
                    f"سيتم الرد عليك في أقرب وقت.\n"
                    f"💡 استخدم /cancel للخروج من وضع الدعم.")
            await safe_send(
                context.bot, user_id, reply_msg, parse_mode='HTML')
        except Exception as e:
            logger.debug(
                "_handle_support_mode: send ack: %s", e)

        logger.info(
            "🆘 SUPPORT_MODE: user=%s ticket=%s media=%s "
            "len=%d error=%s",
            user_id, ticket_id, media_type or "text",
            len(text), ticket_error or "—")

    @staticmethod
    async def _handle_wait_auto_key_text(
        update, context, state=None
    ):
        """v7.18.32 FIX-FSM-1: إدخال كلمة مفتاحية لرد تلقائي."""
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message or not message.text:
            return
        lang = await _ensure_lang(update, context)
        chat_id = (context.user_data or {}).get("auto_chat")

        if chat_id is None:
            StateManager.clear(user_id)
            return

        keyword = message.text.strip()
        if not keyword or len(keyword) > 200:
            await safe_send(
                context.bot, user_id,
                "❌ الكلمة المفتاحية فارغة أو طويلة جداً.",
                parse_mode='HTML')
            return

        try:
            StateManager.set(user_id, UserState.WAIT_REPLY_RESPONSE)
        except Exception as e:
            logger.debug(
                "_handle_wait_auto_key: set state: %s", e)
        context.user_data['reply_trigger_pending'] = keyword
        context.user_data['reply_chat'] = chat_id
        context.user_data['auto_chat'] = chat_id

        try:
            msg = await _trans(
                'reply_enter_response', lang,
                "📝 أرسل الآن نص الرد:")
            await safe_send(
                context.bot, user_id, msg, parse_mode='HTML')
        except Exception:
            pass

        logger.info(
            "✅ WAIT_AUTO_KEY: keyword=%r user=%s chat=%s → "
            "WAIT_REPLY_RESPONSE",
            keyword[:40], user_id, chat_id)

    @staticmethod
    async def _handle_wait_auto_del_text(
        update, context, state=None
    ):
        """حذف رد تلقائي بالكلمة المفتاحية."""
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message or not message.text:
            return
        lang = await _ensure_lang(update, context)
        chat_id = (context.user_data or {}).get("auto_chat")

        if chat_id is None:
            StateManager.clear(user_id)
            return

        if not await is_authorized_in_group(
                context.bot, chat_id, user_id):
            StateManager.clear(user_id)
            context.user_data.pop("auto_chat", None)
            await safe_send(
                context.bot, user_id,
                await _trans(
                    'no_permission', lang,
                    "❌ ليس لديك صلاحية إدارة ردود هذه المجموعة."))
            logger.warning(
                "AUTO-REPLY-DELETE-DENIED user=%s chat=%s",
                user_id, chat_id)
            return

        keyword = message.text.strip()

        def _clear_state():
            try:
                StateManager.clear(user_id)
            except Exception:
                pass
            try:
                context.user_data.pop('auto_chat', None)
            except Exception:
                pass

        if not keyword:
            _clear_state()
            return

        removed = False
        removed_error = None
        definitive = False

        try:
            for name in (
                "remove_auto_reply", "delete_reply", "remove_reply",
                "delete_auto_reply",
            ):
                fn = getattr(DB, name, None)
                if not callable(fn):
                    continue
                try:
                    result = fn(chat_id, keyword)
                    if asyncio.iscoroutine(result):
                        result = await result
                    if isinstance(result, tuple) and result:
                        removed = bool(result[0])
                    else:
                        removed = bool(result)
                    definitive = True
                    break
                except Exception as e:
                    removed_error = str(e)[:100]
                    continue

            if not definitive and removed_error is None:
                try:
                    exists = None
                    fetchval = getattr(DB, "fetchval", None)
                    if callable(fetchval):
                        try:
                            if _db_is_pg():
                                _exists_sql = (
                                    "SELECT 1 FROM auto_replies "
                                    "WHERE chat_id = {} "
                                    f"AND keyword = {_pg_ph(2)} "
                                    "LIMIT 1".format(_pg_ph(1)))
                            else:
                                _exists_sql = (
                                    "SELECT 1 FROM auto_replies "
                                    "WHERE chat_id = ? AND keyword = ? "
                                    "LIMIT 1")
                            exists = fetchval(
                                _exists_sql, (chat_id, keyword))
                            if asyncio.iscoroutine(exists):
                                exists = await exists
                        except Exception as _ee:
                            logger.debug(
                                "auto_del existence check: %s", _ee)
                            exists = None

                    if _db_is_pg():
                        _del_sql = (
                            "DELETE FROM auto_replies "
                            "WHERE chat_id = {} "
                            f"AND keyword = {_pg_ph(2)}".format(_pg_ph(1)))
                    else:
                        _del_sql = (
                            "DELETE FROM auto_replies "
                            "WHERE chat_id = ? AND keyword = ?")

                    if exists:
                        rc = await DB.execute(
                            _del_sql, (chat_id, keyword))
                        removed = True if rc is None else bool(rc)
                        definitive = True
                    elif exists is not None:
                        removed = False
                        definitive = True
                    else:
                        rc = await DB.execute(
                            _del_sql, (chat_id, keyword))
                        removed = True if rc is None else bool(rc)
                        definitive = True
                except Exception as e:
                    removed_error = str(e)[:100]
        except Exception as e:
            removed_error = str(e)[:100]
            logger.warning(
                "_handle_wait_auto_del: %s", e)

        try:
            if removed:
                try:
                    await invalidate_auto_reply_cache(chat_id)
                except Exception:
                    pass
                msg = await _trans(
                    'reply_removed', lang,
                    "✅ تمت إزالة الرد: <code>{trigger}</code>")
                try:
                    msg = msg.format(trigger=escape(keyword))
                except (KeyError, IndexError):
                    pass
                await safe_send(
                    context.bot, user_id, msg, parse_mode='HTML')
            elif definitive:
                msg = await _trans(
                    'reply_not_found', lang,
                    "❌ الرد غير موجود.")
                await safe_send(context.bot, user_id, msg)
            else:
                msg = await _trans(
                    'reply_delete_failed', lang,
                    "❌ فشل الحذف — حاول مجدداً أو /cancel.")
                await safe_send(context.bot, user_id, msg)
        except Exception:
            pass

        if removed or definitive:
            _clear_state()
        else:
            logger.info(
                "⏸️ WAIT_AUTO_DEL: keeping state for retry | "
                "user=%s chat=%s err=%s",
                user_id, chat_id, removed_error or "—")

        logger.info(
            "✅ WAIT_AUTO_DEL: keyword=%r user=%s chat=%s "
            "removed=%s definitive=%s err=%s",
            keyword[:40], user_id, chat_id, removed, definitive,
            removed_error or "—")

    @staticmethod
    async def _handle_wait_penalty_duration_text(
        update, context, state=None
    ):
        """مدة العقوبة الافتراضية."""
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message or not message.text:
            return
        lang = await _ensure_lang(update, context)

        if not _is_dev_user(user_id):
            StateManager.clear(user_id)
            try:
                context.user_data.pop('penalty_type', None)
                context.user_data.pop('pending_action', None)
            except Exception:
                pass
            logger.warning(
                "PENALTY-DURATION-DENIED user=%s", user_id)
            try:
                await safe_send(
                    context.bot, user_id,
                    await _trans('unauthorized', lang, "❌"))
            except Exception:
                pass
            return

        penalty_type = (context.user_data or {}).get("penalty_type")
        if not penalty_type:
            StateManager.clear(user_id)
            try:
                context.user_data.pop('penalty_type', None)
                context.user_data.pop('pending_action', None)
            except Exception:
                pass
            try:
                msg = await _trans(
                    'penalty_session_lost', lang,
                    "⚠️ <b>انتهت الجلسة</b>\n\n"
                    "لم يُحفظ نوع العقوبة — أعد الاختيار من "
                    "قائمة الإعدادات.")
                await safe_send(
                    context.bot, user_id, msg, parse_mode='HTML')
            except Exception:
                pass
            logger.info(
                "⏸️ WAIT_PENALTY_DURATION: لا penalty_type — "
                "أُبلغ المستخدم user=%s", user_id)
            return

        try:
            duration = int(message.text.strip())
            if duration < 0:
                raise ValueError
            if duration > 365 * 86400:
                duration = 365 * 86400
        except (ValueError, TypeError):
            await safe_send(
                context.bot, user_id,
                "❌ قيمة غير صالحة — أرسل عدداً صحيحاً "
                "(0 = دائم).",
                parse_mode='HTML')
            return

        StateManager.clear(user_id)
        try:
            context.user_data.pop('penalty_type', None)
            context.user_data.pop('pending_action', None)
        except Exception:
            pass

        stored = False
        set_error = None
        try:
            setter = getattr(DB, "set_setting", None)
            if callable(setter):
                key = f"penalty_duration_{penalty_type}"
                result = setter(key, str(duration))
                if asyncio.iscoroutine(result):
                    result = await result
                if result is None:
                    stored = True
                else:
                    stored = bool(result)
            else:
                set_error = "DB.set_setting غير متاح"
        except Exception as e:
            set_error = str(e)[:120]
            logger.debug(
                "_handle_wait_penalty_duration: set_setting: %s", e)

        if stored:
            try:
                _PENALTY_DURATION_OVERRIDE_CACHE[penalty_type] = (
                    duration, time.monotonic())
            except Exception:
                pass

        try:
            label_map = {
                "ban": "🚫 حظر", "mute": "🔇 كتم",
                "kick": "👢 طرد", "restrict": "🔒 تقييد",
                "warn": "⚠️ تحذير",
            }
            label = label_map.get(penalty_type, penalty_type)
            duration_str = (
                "دائم" if duration == 0 else f"{duration} ثانية")
            if stored:
                msg = (
                    f"✅ تم تعيين مدة <b>{label}</b> إلى: "
                    f"<b>{duration_str}</b>\n\n"
                    f"💡 ستُطبَّق على العقوبات التالية تلقائياً."
                )
            else:
                msg = (
                    f"⚠️ لم يُحفظ إعداد المدة.\n"
                    f"المحاولة: <b>{label}</b> = "
                    f"<b>{duration_str}</b>"
                )
                if set_error:
                    msg += f"\n\n<code>{escape(set_error)}</code>"
            await safe_send(
                context.bot, user_id, msg, parse_mode='HTML')
        except Exception:
            pass

        logger.info(
            "✅ WAIT_PENALTY_DURATION: type=%s duration=%d "
            "user=%s stored=%s err=%s",
            penalty_type, duration, user_id, stored,
            set_error or "—")

    @staticmethod
    async def _handle_wait_github_url_text(
        update, context, state=None
    ):
        """استيراد ردود من GitHub URL."""
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message or not message.text:
            return
        lang = await _ensure_lang(update, context)
        raw_url = message.text.strip()

        is_dev = _is_dev_user(user_id)

        StateManager.clear(user_id)
        if not is_dev:
            return

        if not _is_safe_url(raw_url):
            await safe_send(
                context.bot, user_id,
                "❌ رابط غير صالح أو غير آمن.",
                parse_mode='HTML')
            return

        imported = False
        count = 0
        error_msg = None
        attempted: List[str] = []
        for name in (
            "import_replies_from_github",
            "import_from_github",
            "import_replies_url",
        ):
            fn = getattr(DB, name, None)
            if not callable(fn):
                continue
            attempted.append(name)
            try:
                result = fn(raw_url)
                if asyncio.iscoroutine(result):
                    result = await result
                if isinstance(result, tuple) and len(result) >= 2:
                    imported = bool(result[0])
                    try:
                        count = int(result[1])
                    except (TypeError, ValueError):
                        count = 0
                elif isinstance(result, int):
                    count = result
                    imported = count > 0
                else:
                    imported = bool(result)
                break
            except Exception as e:
                error_msg = str(e)[:120]
                logger.warning(
                    "_handle_wait_github_url: %s: %s", name, e)
                continue

        if not imported and not attempted:
            logger.warning(
                "🚨 WAIT_GITHUB_URL: لا توجد دالة استيراد في DB "
                "| user=%s url=%r | tried=%s",
                user_id, raw_url[:80],
                ["import_replies_from_github",
                 "import_from_github",
                 "import_replies_url"])

        if imported:
            try:
                await invalidate_auto_reply_cache(-1)
            except Exception:
                pass
            msg = await _trans(
                'import_success', lang,
                "✅ تم استيراد {count} رد من GitHub")
            try:
                msg = msg.format(count=count)
            except (KeyError, IndexError):
                pass
            await safe_send(
                context.bot, user_id, msg, parse_mode='HTML')
        else:
            if not attempted:
                err_text = (
                    "دالة الاستيراد غير متاحة — "
                    "تأكد من نسخة database.py")
            else:
                err_text = error_msg or "فشل غير معروف"
            await safe_send(
                context.bot, user_id,
                f"❌ فشل الاستيراد من GitHub.\n\n"
                f"<i>{escape(err_text)}</i>\n\n"
                f"تأكد من صحة الرابط أو تواصل مع المطور.",
                parse_mode='HTML')

        logger.info(
            "✅ WAIT_GITHUB_URL: url=%r user=%s imported=%s count=%d "
            "attempted=%s",
            raw_url[:80], user_id, imported, count, attempted)

    @staticmethod
    async def handle_private(update, context):
        """v7.18.44 FIX-PRIVATE-DEDUP: تتبّع id(cls)."""
        try:
            if not update.effective_user:
                return
            user_id = update.effective_user.id
            try:
                state = StateManager.get(user_id)
            except Exception as _se:
                logger.warning(
                    "StateManager.get(%s): %s", user_id, _se)
                return
            if state is None:
                return

            try:
                _none_member = getattr(UserState, 'NONE', None)
            except Exception:
                _none_member = None
            if _none_member is not None and (
                    state is _none_member or state == _none_member):
                return
            try:
                state_str = str(state)
            except Exception:
                state_str = ""
            if state_str in ("UserState.NONE", "NONE"):
                return

            if state_str in _EXTERNAL_HANDLED_STATES:
                logger.debug(
                    "⏭️ handle_private: تجاهل %s — "
                    "يتولاها handler خارجي",
                    state_str)
                return

            handler_name = MessageHandlers._PRIVATE_HANDLERS_MAP.get(
                state)
            if not handler_name:
                for candidate in (
                    getattr(state, 'name', None),
                    getattr(state, 'value', None),
                    state_str,
                ):
                    if candidate is None:
                        continue
                    handler_name = (
                        MessageHandlers._PRIVATE_HANDLERS_MAP.get(
                            candidate))
                    if handler_name:
                        break

            if handler_name:
                handler = getattr(
                    MessageHandlers, handler_name, None)
                if handler is None:
                    logger.warning(
                        "⚠️ _PRIVATE_HANDLERS_MAP → %s غير موجود",
                        handler_name)
                else:
                    logger.debug(
                        "↪️ handle_private: محلي %s (state=%r)",
                        handler_name, state)
                    if _accepts_state_arg(handler, handler_name):
                        await handler(update, context, state)
                    else:
                        await handler(update, context)
                    return

            _fallback_paths = (
                ("handlers.handlers_command", "CommandHandlers",
                 "handle_text"),
                ("handlers_command", "CommandHandlers", "handle_text"),
                ("handlers.command", "CommandHandlers", "handle_text"),
                ("command", "CommandHandlers", "handle_text"),
                ("commands", "CommandHandlers", "handle_text"),
                ("handlers.commands", "CommandHandlers", "handle_text"),
                (".handlers_command", "CommandHandlers", "handle_text"),
                (".command", "CommandHandlers", "handle_text"),
            )
            _tried: List[str] = []
            _succeeded = False
            _seen_classes: set = set()
            for mod_name, cls_name, method_name in _fallback_paths:
                try:
                    if mod_name.startswith("."):
                        mod = import_module(
                            mod_name, package=__package__ or None)
                    else:
                        mod = import_module(mod_name)
                except ImportError:
                    _tried.append(f"{mod_name}:no_module")
                    continue
                cls = getattr(mod, cls_name, None)
                if cls is None:
                    _tried.append(f"{mod_name}:no_{cls_name}")
                    continue
                _cls_id = id(cls)
                if _cls_id in _seen_classes:
                    continue
                _seen_classes.add(_cls_id)
                method = getattr(cls, method_name, None)
                if not callable(method):
                    _tried.append(f"{mod_name}:no_{method_name}")
                    continue
                try:
                    await method(update, context)
                    logger.info(
                        "✅ FIX-ROUTE-2: fallback نجح عبر "
                        "%s.%s.%s (state=%r)",
                        mod_name, cls_name, method_name, state)
                    _succeeded = True
                    break
                except Exception as _me:
                    _tried.append(
                        f"{mod_name}:{type(_me).__name__}")
                    logger.warning(
                        "⚠️ FIX-ROUTE-2: %s.%s.%s فشل: %s",
                        mod_name, cls_name, method_name, _me)
            if _succeeded:
                return

            logger.error(
                "🚨 UNHANDLED PRIVATE STATE | user=%s state=%r | "
                "tried=%s | "
                "أضف الحالة إلى _PRIVATE_HANDLERS_MAP أو أصلح "
                "CommandHandlers.handle_text",
                user_id, state, _tried)
            try:
                lang = await _ensure_lang(update, context)
                msg = await _trans(
                    "state_not_handled", lang,
                    "❌ لم أتعرف على العملية.\n\n"
                    "🔍 <b>تشخيص:</b>\n"
                    f"• الحالة الحالية: <code>{escape(str(state))}</code>\n\n"
                    "💡 <b>الحل:</b>\n"
                    "• استخدم /cancel ثم أعد المحاولة من القائمة.\n"
                    "• أو استخدم /start لإعادة التشغيل.")
                await safe_send(context.bot, user_id, msg)
                try:
                    owner_id = int(getattr(
                        CONFIG, 'PRIMARY_OWNER_ID', 0) or 0)
                    if owner_id and owner_id != user_id:
                        await safe_send(
                            context.bot, owner_id,
                            f"🚨 <b>UNHANDLED STATE</b>\n"
                            f"👤 user=<code>{user_id}</code>\n"
                            f"📊 state=<code>{escape(str(state))}</code>\n"
                            "🔎 tried=<code>{}</code>".format(escape(','.join(_tried))),
                            parse_mode='HTML')
                except Exception:
                    pass
                try:
                    await _notify_dev_log(
                        context,
                        f"🚨 <b>UNHANDLED STATE</b>\n"
                        f"👤 <code>{user_id}</code>\n"
                        f"📊 <code>{escape(str(state))}</code>\n"
                        "🔎 <code>{}</code>".format(escape(','.join(_tried))))
                except Exception:
                    pass
            except Exception:
                pass
        except Exception:
            logger.exception("handle_private error")

    @staticmethod
    async def handle_cancel(update, context):
        try:
            if not update.effective_user:
                return
            user_id = update.effective_user.id
            StateManager.clear(user_id)
            context.user_data.pop('ban_chat', None)
            context.user_data.pop('reply_chat', None)
            context.user_data.pop('reply_trigger_pending', None)
            context.user_data.pop('auto_chat', None)
            context.user_data.pop('penalty_type', None)
            context.user_data.pop('awaiting_log_channel_for', None)
            clear_lang_cache(context)
            lang = await _ensure_lang(update, context)
            msg = await _trans(
                'action_cancelled', lang, "✅ تم إلغاء العملية.")
            await safe_send(context.bot, user_id, msg)
        except Exception as e:
            logger.debug("handle_cancel: %s", e)

    @staticmethod
    async def _validate_and_get_word(update, context, lang):
        message = update.effective_message
        if not message or not message.text:
            return None, True
        word = (message.text or "").strip()
        if not word:
            return None, True
        if (len(word) < _BAN_WORD_MIN_LEN
                or len(word) > _BAN_WORD_MAX_LEN):
            user_id = update.effective_user.id
            try:
                err = await _trans(
                    'ban_word_invalid_length', lang,
                    f"❌ يجب أن تكون الكلمة بين "
                    f"{_BAN_WORD_MIN_LEN} و {_BAN_WORD_MAX_LEN} حرف.")
                await safe_send(context.bot, user_id, err)
            except Exception:
                pass
            return None, True
        return word, False

    @staticmethod
    async def _apply_ban_add_rate_limit(update, context, lang) -> bool:
        if not _BAN_ADD_RATE_LIMIT:
            return False
        try:
            user_id = update.effective_user.id
            exceeded = await _check_ban_add_rate(user_id)
            if exceeded:
                msg = await _trans(
                    'ban_word_rate_limited', lang,
                    "⏱️ تمهّل قليلاً — تجاوزت الحد المسموح.")
                try:
                    await safe_send(context.bot, user_id, msg)
                except Exception:
                    pass
                return True
        except Exception as e:
            logger.debug("ban_add rate limit: %s", e)
        return False

    @staticmethod
    async def _finalize_ban_add(context, user_id, success: bool):
        if not success:
            return
        try:
            StateManager.clear(user_id)
        except Exception:
            pass
        try:
            context.user_data.pop('ban_chat', None)
            context.user_data.pop('reply_chat', None)
            context.user_data.pop('reply_trigger_pending', None)
        except Exception:
            pass

    @staticmethod
    async def handle_add_banned_word(update, context):
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message or not message.text:
            return
        lang = await _ensure_lang(update, context)
        chat_id = context.user_data.get('ban_chat')
        if chat_id is None:
            StateManager.clear(user_id)
            return
        if chat_id == -1:
            return await MessageHandlers.handle_add_global_banned_word(
                update, context)
        if await MessageHandlers._apply_ban_add_rate_limit(
                update, context, lang):
            return
        word, err = await MessageHandlers._validate_and_get_word(
            update, context, lang)
        if err:
            return
        success = False
        try:
            if _HAS_BWM and BannedWordsManager is not None:
                ok, reason = await BannedWordsManager.add(
                    word=word, user_id=user_id,
                    scope=BannedScope.GROUP,
                    chat_id=chat_id, bot=context.bot)
                if ok:
                    tmpl = await _trans(
                        'ban_word_added', lang,
                        "✅ تمت إضافة الكلمة: <code>{word}</code>")
                    await safe_send(
                        context.bot, user_id,
                        _fmt(tmpl, word=escape(word)),
                        parse_mode='HTML')
                    success = True
                elif reason == 'duplicate':
                    msg = await _trans(
                        'ban_word_duplicate', lang,
                        "❌ الكلمة موجودة مسبقاً.")
                    await safe_send(context.bot, user_id, msg)
                    success = True
                elif reason == 'no_perms':
                    msg = await _trans(
                        'ban_add_no_perms', lang,
                        "❌ لم تعد مشرفاً في هذه المجموعة.")
                    await safe_send(context.bot, user_id, msg)
                    StateManager.clear(user_id)
                    context.user_data.pop('ban_chat', None)
                    return
                elif reason == 'invalid':
                    msg = await _trans(
                        'ban_word_invalid_length', lang,
                        "❌ كلمة غير صالحة.")
                    await safe_send(context.bot, user_id, msg)
                else:
                    msg = await _trans(
                        'ban_word_add_failed', lang,
                        "❌ فشل الحفظ — حاول مجدداً.")
                    await safe_send(context.bot, user_id, msg)
            else:
                try:
                    is_admin = await _check_admin_in_chat(
                        context, chat_id, user_id)
                except Exception:
                    is_admin = False
                if not is_admin:
                    try:
                        msg = await _trans(
                            'ban_add_no_perms', lang,
                            "❌ لم تعد مشرفاً في هذه المجموعة.")
                        await safe_send(context.bot, user_id, msg)
                    except Exception:
                        pass
                    StateManager.clear(user_id)
                    context.user_data.pop('ban_chat', None)
                    return
                result = await DB.add_banned_word(
                    chat_id, word, user_id)
                added_ok, is_duplicate = (
                    result if isinstance(result, tuple)
                    and len(result) == 2
                    else (bool(result), False))
                if added_ok:
                    await _invalidate_banned_words_cache(chat_id)
                    tmpl = await _trans(
                        'ban_word_added', lang,
                        "✅ تمت إضافة الكلمة: <code>{word}</code>")
                    await safe_send(
                        context.bot, user_id,
                        _fmt(tmpl, word=escape(word)),
                        parse_mode='HTML')
                    success = True
                elif is_duplicate:
                    msg = await _trans(
                        'ban_word_duplicate', lang,
                        "❌ الكلمة موجودة مسبقاً.")
                    await safe_send(context.bot, user_id, msg)
                    success = True
                else:
                    msg = await _trans(
                        'ban_word_add_failed', lang,
                        "❌ فشل الحفظ — حاول مجدداً.")
                    await safe_send(context.bot, user_id, msg)
        except Exception as e:
            logger.error("add_banned_word(%s): %s", chat_id, e)
            try:
                msg = await _trans(
                    'ban_word_add_failed', lang,
                    "❌ فشل الحفظ — حاول مجدداً.")
                await safe_send(context.bot, user_id, msg)
            except Exception:
                pass
        finally:
            await MessageHandlers._finalize_ban_add(
                context, user_id, success)

    @staticmethod
    async def handle_add_global_banned_word(update, context):
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        lang = await _ensure_lang(update, context)
        if not _is_dev_user(user_id):
            try:
                msg = await _trans(
                    'ban_add_no_perms', lang,
                    "❌ صلاحيات غير كافية.")
                await safe_send(context.bot, user_id, msg)
            except Exception:
                pass
            StateManager.clear(user_id)
            context.user_data.pop('ban_chat', None)
            return
        if await MessageHandlers._apply_ban_add_rate_limit(
                update, context, lang):
            return
        word, err = await MessageHandlers._validate_and_get_word(
            update, context, lang)
        if err:
            return
        success = False
        try:
            if _HAS_BWM and BannedWordsManager is not None:
                ok, reason = await BannedWordsManager.add(
                    word=word, user_id=user_id,
                    scope=BannedScope.GLOBAL, bot=context.bot)
                if ok:
                    tmpl = await _trans(
                        'ban_word_added_global', lang,
                        "✅ تمت إضافة الكلمة العالمية: "
                        "<code>{word}</code>")
                    await safe_send(
                        context.bot, user_id,
                        _fmt(tmpl, word=escape(word)),
                        parse_mode='HTML')
                    success = True
                elif reason == 'duplicate':
                    msg = await _trans(
                        'ban_word_duplicate', lang,
                        "❌ الكلمة موجودة مسبقاً.")
                    await safe_send(context.bot, user_id, msg)
                    success = True
                else:
                    msg = await _trans(
                        'ban_word_add_failed', lang,
                        "❌ فشل الحفظ — حاول مجدداً.")
                    await safe_send(context.bot, user_id, msg)
            else:
                result = await DB.add_banned_word(-1, word, user_id)
                added_ok, is_duplicate = (
                    result if isinstance(result, tuple)
                    and len(result) == 2
                    else (bool(result), False))
                if added_ok:
                    await _invalidate_banned_words_cache(None)
                    tmpl = await _trans(
                        'ban_word_added_global', lang,
                        "✅ تمت إضافة الكلمة العالمية: "
                        "<code>{word}</code>")
                    await safe_send(
                        context.bot, user_id,
                        _fmt(tmpl, word=escape(word)),
                        parse_mode='HTML')
                    success = True
                elif is_duplicate:
                    msg = await _trans(
                        'ban_word_duplicate', lang,
                        "❌ الكلمة موجودة مسبقاً.")
                    await safe_send(context.bot, user_id, msg)
                    success = True
                else:
                    msg = await _trans(
                        'ban_word_add_failed', lang,
                        "❌ فشل الحفظ — حاول مجدداً.")
                    await safe_send(context.bot, user_id, msg)
        except Exception as e:
            logger.error("add_global_banned_word: %s", e)
            try:
                msg = await _trans(
                    'ban_word_add_failed', lang,
                    "❌ فشل الحفظ — حاول مجدداً.")
                await safe_send(context.bot, user_id, msg)
            except Exception:
                pass
        finally:
            await MessageHandlers._finalize_ban_add(
                context, user_id, success)

    @staticmethod
    async def handle_remove_banned_word(update, context):
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message or not message.text:
            return
        lang = await _ensure_lang(update, context)
        chat_id = context.user_data.get('ban_chat')
        if chat_id is None:
            StateManager.clear(user_id)
            return
        if chat_id == -1:
            return await MessageHandlers.handle_remove_global_banned_word(
                update, context)
        if await MessageHandlers._apply_ban_add_rate_limit(
                update, context, lang):
            return
        word, err = await MessageHandlers._validate_and_get_word(
            update, context, lang)
        if err:
            return
        success = False
        try:
            removed = False
            reason = None
            if _HAS_BWM and BannedWordsManager is not None:
                ok, reason = await BannedWordsManager.remove(
                    word=word, user_id=user_id,
                    scope=BannedScope.GROUP,
                    chat_id=chat_id, bot=context.bot)
                removed = bool(ok)
            else:
                try:
                    is_admin = await _check_admin_in_chat(
                        context, chat_id, user_id)
                except Exception:
                    is_admin = False
                if not is_admin:
                    try:
                        msg = await _trans(
                            'ban_add_no_perms', lang,
                            "❌ لم تعد مشرفاً في هذه المجموعة.")
                        await safe_send(context.bot, user_id, msg)
                    except Exception:
                        pass
                    StateManager.clear(user_id)
                    context.user_data.pop('ban_chat', None)
                    return
                for method_name in (
                    'remove_banned_word', 'delete_banned_word',
                    'remove_banned_word_by_text',
                ):
                    fn = getattr(DB, method_name, None)
                    if not callable(fn):
                        continue
                    try:
                        result = fn(chat_id, word)
                        if asyncio.iscoroutine(result):
                            result = await result
                        removed = bool(result)
                        break
                    except Exception as e:
                        logger.debug(
                            "DB.%s failed: %s", method_name, e)
                        continue
            if removed:
                if not (_HAS_BWM and BannedWordsManager is not None):
                    await _invalidate_banned_words_cache(chat_id)
                tmpl = await _trans(
                    'ban_word_removed', lang,
                    "✅ تمت إزالة الكلمة: <code>{word}</code>")
                await safe_send(
                    context.bot, user_id,
                    _fmt(tmpl, word=escape(word)),
                    parse_mode='HTML')
                success = True
            elif reason == 'no_perms':
                msg = await _trans(
                    'ban_add_no_perms', lang,
                    "❌ لم تعد مشرفاً في هذه المجموعة.")
                await safe_send(context.bot, user_id, msg)
                StateManager.clear(user_id)
                context.user_data.pop('ban_chat', None)
                return
            else:
                msg = await _trans(
                    'ban_word_not_found', lang,
                    "❌ الكلمة غير موجودة في القائمة.")
                await safe_send(context.bot, user_id, msg)
                success = True
        except Exception as e:
            logger.error("remove_banned_word(%s): %s", chat_id, e)
            try:
                msg = await _trans(
                    'ban_word_remove_failed', lang,
                    "❌ فشلت الإزالة — حاول مجدداً.")
                await safe_send(context.bot, user_id, msg)
            except Exception:
                pass
        finally:
            await MessageHandlers._finalize_ban_add(
                context, user_id, success)

    @staticmethod
    async def handle_remove_global_banned_word(update, context):
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        lang = await _ensure_lang(update, context)
        if not _is_dev_user(user_id):
            try:
                msg = await _trans(
                    'ban_add_no_perms', lang,
                    "❌ صلاحيات غير كافية.")
                await safe_send(context.bot, user_id, msg)
            except Exception:
                pass
            StateManager.clear(user_id)
            context.user_data.pop('ban_chat', None)
            return
        if await MessageHandlers._apply_ban_add_rate_limit(
                update, context, lang):
            return
        word, err = await MessageHandlers._validate_and_get_word(
            update, context, lang)
        if err:
            return
        success = False
        try:
            removed = False
            if _HAS_BWM and BannedWordsManager is not None:
                ok, reason = await BannedWordsManager.remove(
                    word=word, user_id=user_id,
                    scope=BannedScope.GLOBAL)
                removed = bool(ok)
            else:
                for method_name in (
                    'remove_banned_word', 'delete_banned_word',
                    'remove_banned_word_by_text',
                ):
                    fn = getattr(DB, method_name, None)
                    if not callable(fn):
                        continue
                    try:
                        result = fn(-1, word)
                        if asyncio.iscoroutine(result):
                            result = await result
                        removed = bool(result)
                        break
                    except Exception:
                        continue
            if removed:
                if not (_HAS_BWM and BannedWordsManager is not None):
                    await _invalidate_banned_words_cache(None)
                tmpl = await _trans(
                    'ban_word_removed_global', lang,
                    "✅ تمت إزالة الكلمة العالمية: "
                    "<code>{word}</code>")
                await safe_send(
                    context.bot, user_id,
                    _fmt(tmpl, word=escape(word)),
                    parse_mode='HTML')
                success = True
            else:
                msg = await _trans(
                    'ban_word_not_found', lang,
                    "❌ الكلمة غير موجودة في القائمة.")
                await safe_send(context.bot, user_id, msg)
                success = True
        except Exception as e:
            logger.error("remove_global_banned_word: %s", e)
            try:
                msg = await _trans(
                    'ban_word_remove_failed', lang,
                    "❌ فشلت الإزالة — حاول مجدداً.")
                await safe_send(context.bot, user_id, msg)
            except Exception:
                pass
        finally:
            await MessageHandlers._finalize_ban_add(
                context, user_id, success)

    @staticmethod
    async def _save_reply_and_finish(
        update, context, chat_id, trigger, response, lang, user_id,
    ):
        success = False
        try:
            if not await is_authorized_in_group(
                    context.bot, chat_id, user_id):
                await safe_send(
                    context.bot, user_id,
                    await _trans(
                        'no_permission', lang,
                        "❌ ليس لديك صلاحية إدارة ردود هذه المجموعة."))
                return
            add_fn = None
            for name in (
                'add_auto_reply', 'add_reply', 'save_reply'):
                fn = getattr(DB, name, None)
                if callable(fn):
                    add_fn = fn
                    break
            if add_fn is None:
                logger.error("❌ لا توجد دالة add_auto_reply في DB")
                return
            result = add_fn(chat_id, trigger, response)
            if asyncio.iscoroutine(result):
                result = await result
            added_ok = (
                bool(result) if not isinstance(result, tuple)
                else result[0])
            if added_ok:
                try:
                    await invalidate_auto_reply_cache(chat_id)
                except Exception:
                    pass
                tmpl = await _trans(
                    'reply_added', lang,
                    "✅ تمت إضافة الرد:\n<b>{trigger}</b> → {response}")
                await safe_send(
                    context.bot, user_id,
                    _fmt(
                        tmpl,
                        trigger=escape(trigger),
                        response=escape(response[:100])),
                    parse_mode='HTML')
                success = True
            else:
                msg = await _trans(
                    'reply_duplicate', lang,
                    "❌ الرد موجود مسبقاً.")
                await safe_send(context.bot, user_id, msg)
                success = True
        except Exception as e:
            logger.error("_save_reply_and_finish: %s", e)
            try:
                msg = await _trans(
                    'reply_add_failed', lang,
                    "❌ فشل حفظ الرد.")
                await safe_send(context.bot, user_id, msg)
            except Exception:
                pass
        finally:
            try:
                context.user_data.pop('reply_trigger_pending', None)
            except Exception:
                pass
            await MessageHandlers._finalize_ban_add(
                context, user_id, success)

    @staticmethod
    async def handle_add_reply(update, context, state=None):
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message or not message.text:
            return
        lang = await _ensure_lang(update, context)
        chat_id = context.user_data.get('reply_chat')
        if chat_id is None:
            StateManager.clear(user_id)
            return
        state_name = None
        for candidate in (
            getattr(state, 'name', None),
            getattr(state, 'value', None),
            str(state) if state is not None else None,
        ):
            if candidate:
                state_name = str(candidate)
                break
        raw = message.text.strip()
        if not raw:
            return

        if state_name == "WAIT_REPLY_TRIGGER":
            trigger = raw
            context.user_data['reply_trigger_pending'] = trigger
            try:
                StateManager.set(
                    user_id, UserState.WAIT_REPLY_RESPONSE)
            except Exception as _se:
                logger.debug("StateManager.set: %s", _se)
            try:
                msg = await _trans(
                    'reply_enter_response', lang,
                    "📝 أرسل الآن نص الرد:")
                await safe_send(context.bot, user_id, msg)
            except Exception:
                pass
            return

        if state_name == "WAIT_REPLY_RESPONSE":
            trigger = context.user_data.pop(
                'reply_trigger_pending', None)
            if not trigger:
                try:
                    msg = await _trans(
                        'reply_session_lost', lang,
                        "❌ فُقدت الجلسة — ابدأ من جديد.")
                    await safe_send(context.bot, user_id, msg)
                except Exception:
                    pass
                StateManager.clear(user_id)
                context.user_data.pop('reply_chat', None)
                return
            response = raw
            await MessageHandlers._save_reply_and_finish(
                update, context, chat_id, trigger, response,
                lang, user_id)
            return

        if state_name in (None, "WAIT_REPLY_ADD"):
            if " | " not in raw:
                try:
                    msg = await _trans(
                        'reply_invalid_format', lang,
                        "❌ الصيغة: <code>النص المُشغِّل | الرد</code>")
                    await safe_send(
                        context.bot, user_id, msg, parse_mode='HTML')
                except Exception:
                    pass
                return
            trigger, response = raw.split(" | ", 1)
            trigger = trigger.strip()
            response = response.strip()
            if not trigger or not response:
                return
            await MessageHandlers._save_reply_and_finish(
                update, context, chat_id, trigger, response,
                lang, user_id)
            return

        logger.debug(
            "handle_add_reply: state_name=%r غير متوقّع", state_name)

    @staticmethod
    async def handle_remove_reply(update, context, state=None):
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message or not message.text:
            return
        lang = await _ensure_lang(update, context)
        chat_id = context.user_data.get('reply_chat')
        if chat_id is None:
            StateManager.clear(user_id)
            return
        try:
            is_admin = await _check_admin_in_chat(
                context, chat_id, user_id)
        except Exception:
            is_admin = False
        if not is_admin:
            StateManager.clear(user_id)
            context.user_data.pop('reply_chat', None)
            return
        trigger = message.text.strip()
        if not trigger:
            return
        success = False
        try:
            removed = False
            for name in (
                'remove_auto_reply', 'delete_reply', 'remove_reply'):
                fn = getattr(DB, name, None)
                if not callable(fn):
                    continue
                try:
                    result = fn(chat_id, trigger)
                    if asyncio.iscoroutine(result):
                        result = await result
                    removed = bool(result)
                    break
                except Exception:
                    continue
            if removed:
                try:
                    await invalidate_auto_reply_cache(chat_id)
                except Exception:
                    pass
                msg = await _trans(
                    'reply_removed', lang,
                    "✅ تمت إزالة الرد: <code>{trigger}</code>")
                await safe_send(
                    context.bot, user_id,
                    _fmt(msg, trigger=escape(trigger)),
                    parse_mode='HTML')
                success = True
            else:
                msg = await _trans(
                    'reply_not_found', lang,
                    "❌ الرد غير موجود.")
                await safe_send(context.bot, user_id, msg)
                success = True
        except Exception as e:
            logger.error("handle_remove_reply: %s", e)
        finally:
            await MessageHandlers._finalize_ban_add(
                context, user_id, success)

    @staticmethod
    async def handle_service(update, context):
        if not update.effective_chat or not update.effective_message:
            return
        chat_id = update.effective_chat.id
        message = update.effective_message
        is_service = any([
            message.new_chat_members,
            message.left_chat_member,
            message.new_chat_title,
            message.new_chat_photo,
            message.delete_chat_photo,
            message.pinned_message,
            getattr(message, 'video_chat_started', None),
            getattr(message, 'video_chat_ended', None),
            getattr(message, 'video_chat_scheduled', None),
            getattr(message, 'video_chat_participants_invited', None),
            getattr(message, 'forum_topic_created', None),
            getattr(message, 'forum_topic_closed', None),
            getattr(message, 'forum_topic_reopened', None),
            getattr(message, 'general_forum_topic_hidden', None),
            getattr(message, 'general_forum_topic_unhidden', None),
        ])
        if not is_service:
            return
        try:
            settings = await get_security_settings_cached(chat_id)
            if _as_bool(settings.get('delete_service'), False):
                await _safe_delete_message(
                    context.bot, chat_id, message.message_id,
                    context=context)
        except Exception:
            pass

    @staticmethod
    async def handle_join_request(update, context):
        if not update.effective_chat or not update.effective_user:
            return
        chat_id = update.effective_chat.id
        user_id = update.effective_user.id
        settings = await get_security_settings_cached(chat_id)
        if _as_bool(settings.get('auto_reject_join'), False):
            try:
                await context.bot.decline_chat_join_request(
                    chat_id, user_id)
                return
            except Exception as e:
                logger.warning("decline join: %s", e)
        if _as_bool(settings.get('auto_approve_join'), False):
            try:
                await context.bot.approve_chat_join_request(
                    chat_id, user_id)
            except Exception as e:
                logger.warning("approve join: %s", e)


# ═══════════════════════════════════════════════════════════════════
# /autoblocked command
# ═══════════════════════════════════════════════════════════════════

async def handle_autoblocked_command(update, context):
    if not update.effective_user or not update.effective_message:
        return
    user_id = update.effective_user.id
    owner_id = int(getattr(CONFIG, 'PRIMARY_OWNER_ID', 0) or 0)
    if user_id != owner_id:
        return
    if not _HAS_AUTO_BLOCK:
        await safe_send(
            context.bot, update.effective_chat.id,
            "❌ نظام auto-block غير مفعّل")
        return
    args = list(context.args or [])
    chat_id = update.effective_chat.id
    if args and args[0].lower() in (
            "remove", "del", "delete") and len(args) > 1:
        try:
            src_id = int(args[1])
            ok = await _remove_blocked_source(src_id)
            if ok:
                await safe_send(
                    context.bot, chat_id,
                    f"✅ أُزيل المصدر: <code>{src_id}</code>",
                    parse_mode='HTML')
            else:
                await safe_send(
                    context.bot, chat_id,
                    f"⚠️ لم يُوجَد: <code>{src_id}</code>",
                    parse_mode='HTML')
        except (ValueError, TypeError):
            await safe_send(
                context.bot, chat_id,
                "❌ استخدام: <code>/autoblocked remove ID</code>",
                parse_mode='HTML')
        return
    page = 1
    if args:
        try:
            page = max(1, int(args[0]))
        except (ValueError, TypeError):
            page = 1
    page_size = 20
    offset = (page - 1) * page_size
    sources = await _list_blocked_sources(
        limit=page_size + 1 + offset)
    try:
        sources_slice = list(sources)[offset:offset + page_size]
        has_more = len(sources) > offset + page_size
    except Exception:
        sources_slice = list(sources)[:page_size]
        has_more = False
    if not sources_slice and page == 1:
        await safe_send(
            context.bot, chat_id,
            "✨ القائمة السوداء التلقائية فارغة")
        return
    lines = [
        "🚫 <b>المصادر المحجوبة تلقائياً</b>",
        f"📄 صفحة {page}",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for s in sources_slice:
        try:
            sid = s.get('source_id')
            name = str(s.get('source_name') or '')[:30]
            hits = s.get('hit_count', 0)
            stype = s.get('source_type', '?')
            reason = str(s.get('reason', ''))[:20]
            lines.append(
                f"• <code>{sid}</code> "
                f"<b>{escape(name)}</b> "
                f"({hits}×, {stype}, {reason})")
        except Exception:
            continue
    lines.append("")
    if has_more:
        lines.append(
            f"▶️ للمزيد: <code>/autoblocked {page + 1}</code>")
    lines.append("🗑️ للحذف: <code>/autoblocked remove ID</code>")
    await safe_send(
        context.bot, chat_id,
        "\n".join(lines),
        parse_mode='HTML')


# ═══════════════════════════════════════════════════════════════════
# /cache_stats command (developer-only)
# ═══════════════════════════════════════════════════════════════════

async def handle_cache_stats_command(update, context):
    if not update.effective_user or not update.effective_message:
        return
    user_id = update.effective_user.id
    if not _is_dev_user(user_id):
        return
    chat_id = update.effective_chat.id
    now = time.monotonic()
    lines: List[str] = [
        "📊 <b>Cache Statistics</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    lines.append("")
    lines.append("<b>📚 Banned Words</b>")
    try:
        from handlers.messages import (
            get_merged_cache_size,
            get_merged_cache_snapshot,
            MERGED_CACHE_TTL,
            MERGED_CACHE_MAX,
        )
        size = get_merged_cache_size()
        status = "✅" if size < MERGED_CACHE_MAX * 0.8 else "⚠️"
        lines.append(
            f"  • {status} merged_words: "
            f"<b>{size}</b> / {MERGED_CACHE_MAX}")
        lines.append(
            f"  • TTL: <code>{MERGED_CACHE_TTL:.0f}s</code>")
        snapshot = get_merged_cache_snapshot()
        if snapshot:
            try:
                first_cid, (first_words, first_ts) = next(
                    iter(snapshot.items()))
                age = now - first_ts
                lines.append(
                    f"  • أقدم إدخال: <code>{first_cid}</code> "
                    f"({len(first_words)} كلمة، {age:.0f}s)")
            except Exception:
                pass
    except ImportError:
        lines.append(
            "  ⚠️ <code>banned_words_manager غير متاح</code>")
    except Exception as _e:
        lines.append(f"  ❌ <code>{escape(str(_e)[:60])}</code>")

    lines.append("")
    lines.append("<b>💾 handlers_message caches</b>")
    _cache_specs = [
        (
            "group_log_channel",
            _group_log_channel_cache,
            _GROUP_LOG_CHANNEL_CACHE_MAX,
            _GROUP_LOG_CHANNEL_CACHE_TTL,
        ),
        (
            "sec_settings_local",
            _sec_settings_local_cache,
            _SEC_SETTINGS_LOCAL_MAX,
            _SEC_SETTINGS_LOCAL_TTL,
        ),
        (
            "ars_local",
            _ars_local_cache,
            _ARS_LOCAL_MAX,
            _ARS_LOCAL_TTL,
        ),
        (
            "admin_check",
            _admin_check_cache,
            _ADMIN_CHECK_CACHE_MAX,
            _ADMIN_CHECK_CACHE_TTL,
        ),
        (
            "penalty_duration_override",
            _PENALTY_DURATION_OVERRIDE_CACHE,
            _PENALTY_DURATION_OVERRIDE_MAX,
            _PENALTY_DURATION_OVERRIDE_TTL,
        ),
        (
            "translation_cache",
            _TRANSLATION_CACHE,
            _TRANSLATION_CACHE_MAX,
            _TRANSLATION_CACHE_TTL,
        ),
        (
            "bot_delete_perm",
            _bot_delete_perm_cache,
            _BOT_DELETE_PERM_MAX,
            _BOT_DELETE_PERM_TTL,
        ),
    ]
    for name, cache, max_size, ttl in _cache_specs:
        try:
            size = len(cache)
            status = "✅" if size < max_size * 0.8 else "⚠️"
            lines.append(
                f"  • {status} <code>{name}</code>: "
                f"<b>{size}</b> / {max_size} "
                f"<i>(ttl={ttl:.0f}s)</i>")
        except Exception:
            lines.append(f"  • ❌ <code>{name}</code>: error")
    try:
        if _dev_log_cache is not None:
            age = now - _dev_log_cache_ts
            lines.append(
                f"  • ✅ <code>dev_log</code>: نشط "
                f"<i>(age={age:.0f}s)</i>")
        else:
            lines.append("  • ⬜ <code>dev_log</code>: فارغ")
    except Exception:
        pass

    lines.append("")
    lines.append("<b>🌊 Flood Tracker</b>")
    try:
        stats = _flood_tracker_stats()
        keys = stats.get("keys", 0)
        max_keys = stats.get("max_keys", 0)
        status = "✅" if keys < max_keys * 0.8 else "⚠️"
        lines.append(
            f"  • {status} active: <b>{keys}</b> / {max_keys}")
        lines.append(
            f"  • ban_add: <b>{stats.get('ban_add_keys', 0)}</b>")
        lines.append(
            f"  • cooldown: "
            f"<b>{stats.get('cooldown_keys', 0)}</b>")
        lines.append(
            f"  • stale_sec: "
            f"<code>{stats.get('stale_sec', '?')}s</code>")
    except Exception as _e:
        lines.append(f"  ❌ <code>{escape(str(_e)[:60])}</code>")

    lines.append("")
    lines.append("<b>🗑️ Delete Failures</b>")
    try:
        lines.append(
            f"  • counter: <b>{len(_delete_failure_counter)}</b>")
        lines.append(
            f"  • notified_chats: "
            f"<b>{len(_delete_failure_notified)}</b>")
    except Exception:
        pass

    lines.append("")
    lines.append("<b>🔐 Private Handlers</b>")
    try:
        with _private_sig_cache_lock:
            size = len(_private_handler_signature_cache)
        lines.append(
            f"  • signature_cache: <b>{size}</b> / "
            f"{_PRIVATE_SIG_CACHE_MAX}")
        lines.append(
            f"  • states_mapped: "
            f"<b>{len(MessageHandlers._PRIVATE_HANDLERS_MAP)}</b>")
        lines.append(
            f"  • external_handled: "
            f"<b>{len(_EXTERNAL_HANDLED_STATES)}</b>")
    except Exception:
        pass

    lines.append("")
    lines.append("<b>🚫 Compiled Patterns</b>")
    try:
        lines.append(
            f"  • banned_patterns: "
            f"<b>{len(_compiled_banned_patterns)}</b> / "
            f"{MAX_COMPILED_BANNED_PATTERNS}")
        lines.append(
            f"  • spaced_patterns: "
            f"<b>{len(_compiled_spaced_patterns)}</b> / "
            f"{MAX_COMPILED_BANNED_PATTERNS}")
    except Exception:
        pass

    lines.append("")
    lines.append("<b>⚙️ Group Rate Limiters</b>")
    try:
        size = len(GroupRateLimiterManager._limiters)
        status = "✅" if size < MAX_GROUP_LIMITERS_CACHE * 0.8 else "⚠️"
        lines.append(
            f"  • {status} limiters: <b>{size}</b> / "
            f"{MAX_GROUP_LIMITERS_CACHE}")
    except Exception:
        pass

    lines.append("")
    lines.append("<b>📝 Log Rate Trackers</b>")
    try:
        lines.append(
            f"  • log_rate: <b>{len(_log_rate_tracker)}</b>")
        lines.append(
            f"  • dev_log_rate: <b>{len(_dev_log_rate_tracker)}</b>")
    except Exception:
        pass

    lines.append("")
    lines.append("<b>🔄 Background Tasks</b>")
    try:
        lines.append(
            f"  • log: <b>{len(_running_log_tasks)}</b>")
        lines.append(
            f"  • bg: <b>{len(_running_bg_tasks)}</b>")
        lines.append(
            f"  • delete: <b>{len(_running_delete_tasks)}</b>")
        lines.append(
            f"  • log_dispatch_failures: "
            f"<b>{_log_dispatch_failures}</b>")
    except Exception:
        pass

    if _HAS_DET_RUN_IN_POOL and _detectors_module is not None:
        lines.append("")
        lines.append("<b>🛡️ Detectors Pool</b>")
        try:
            _get_pool = getattr(
                _detectors_module, "_get_shared_pool", None)
            if callable(_get_pool):
                pool = _get_pool()
                max_workers = getattr(pool, "_max_workers", "?")
                lines.append(
                    f"  • max_workers: <b>{max_workers}</b>")
                lines.append("  • status: ✅ نشط")
            else:
                lines.append(
                    "  • ⚠️ <code>_get_shared_pool غير متاح</code>")
        except Exception:
            pass

    lines.append("")
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    try:
        now_str = TimeUtils.mecca_now().strftime('%Y-%m-%d %H:%M:%S')
    except Exception:
        now_str = _utc_now_str()
    lines.append(f"🕐 {now_str}")
    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3990] + "\n…"
    try:
        await safe_send(context.bot, chat_id, text, parse_mode='HTML')
    except Exception as e:
        logger.warning("handle_cache_stats_command send: %s", e)


# ═══════════════════════════════════════════════════════════════════
# /db_idle command (developer-only)
# ═══════════════════════════════════════════════════════════════════

async def handle_db_idle_command(update, context):
    if not update.effective_user or not update.effective_message:
        return
    user_id = update.effective_user.id
    if not _is_dev_user(user_id):
        return
    chat_id = update.effective_chat.id
    audit_fn = getattr(DB, 'audit_idle_in_transactions', None)
    if not callable(audit_fn):
        await safe_send(
            context.bot, chat_id,
            "⚠️ <b>غير متاح</b>\n"
            "يتطلب <code>database.py v7.7.62+</code>",
            parse_mode='HTML')
        return
    try:
        report = await audit_fn()
    except Exception as e:
        logger.warning("handle_db_idle_command query: %s", e)
        await safe_send(
            context.bot, chat_id,
            f"❌ <b>فشل الاستعلام</b>\n"
            f"<code>{escape(str(e)[:120])}</code>",
            parse_mode='HTML')
        return
    if not isinstance(report, dict):
        await safe_send(context.bot, chat_id, "❌ رد غير متوقع من DB")
        return
    count = int(report.get('count') or 0)
    if count == 0:
        await safe_send(
            context.bot, chat_id,
            "✅ <b>لا idle-in-transaction</b>\n"
            "<i>قاعدة البيانات نظيفة — لا اتصالات عالقة.</i>",
            parse_mode='HTML')
        return
    app_matches = int(report.get('app_matches') or 0)
    total = int(report.get('total_idle_tx') or 0)
    min_secs = report.get('min_seconds_used')
    app_filter = report.get('app_filter')
    lines = [
        f"🔴 <b>Idle-in-Transaction: {count}</b>",
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]
    if app_matches:
        lines.append(
            f"🚨 <b>{app_matches}</b> من تطبيقنا "
            f"(<code>{escape(str(app_filter or 'relax_bot'))}</code>)")
    if total != count and total > 0:
        lines.append(
            f"📈 إجمالي كل التطبيقات: <b>{total}</b>")
    if min_secs is not None:
        lines.append(
            f"⏱️ الحد الأدنى للخمول: "
            f"<code>{min_secs}s</code>")
    lines.append("")
    lines.append("<b>التفاصيل:</b>")
    lines.append("")
    items = report.get('items') or []
    for item in items[:10]:
        try:
            pid = item.get('pid')
            app = item.get('app') or '?'
            idle = item.get('idle_sec', 0)
            tx_age = item.get('tx_age_sec', 0)
            xmin = item.get('backend_xmin') or '—'
            user_name = item.get('user') or '?'
            client = item.get('client') or 'local'
            q = (item.get('query') or '').strip()[:120]
            lines.append(
                f"🔴 <b>pid</b>=<code>{pid}</code> "
                f"[<code>{escape(str(app))}</code>]")
            lines.append(
                f"   👤 user=<code>{escape(str(user_name))}</code> "
                f"| client=<code>{escape(str(client))}</code>")
            lines.append(
                f"   ⏱️ idle=<b>{idle}s</b> "
                f"| tx_age=<b>{tx_age}s</b>")
            lines.append(
                f"   🔒 xmin=<code>{escape(str(xmin))}</code>")
            if q:
                lines.append(f"   <i>{escape(q)}</i>")
            lines.append("")
        except Exception:
            continue
    if count > 10:
        lines.append(
            f"<i>… و{count - 10} اتصال آخر (غير معروض)</i>")
        lines.append("")
    lines.append("━━━━━━━━━━━━━━━━━━━━━━")
    lines.append("💡 <b>الحل:</b>")
    lines.append(
        "• راجع <code>database.py v7.7.61</code> (TX-1..4)")
    lines.append("• تأكد من عدم وجود معاملات طويلة في الكود")
    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3990] + "\n…"
    try:
        await safe_send(context.bot, chat_id, text, parse_mode='HTML')
    except Exception as e:
        logger.warning("handle_db_idle_command send: %s", e)


# ═══════════════════════════════════════════════════════════════════
# Public API
# ═══════════════════════════════════════════════════════════════════

__all__ = [
    "MessageHandlers", "GroupRateLimiterManager",
    "clear_lang_cache", "get_security_settings_cached",
    "get_auto_reply_settings_cached", "invalidate_security_cache",
    "invalidate_auto_reply_cache", "apply_violation_penalty",
    "is_forwarded", "extract_forward_info",
    "get_forward_detection_reason", "get_forward_info",
    "notify_group_log", "shutdown_log_dispatcher",
    "shutdown_delete_tasks", "shutdown_bg_tasks",
    "register_shutdown_handlers",
    "_lazy_init_columns", "_reset_shutdown_for_tests",
    "FEATURE_LOG_DELETIONS", "FEATURE_LOG_PENALTIES",
    "FEATURE_LOG_GIFTS", "FEATURE_LOG_ADMIN_CHANGES",
    "SPAM_SCORE_THRESHOLD", "POSTBOT_AUTO_BLOCK_CONFIDENCE",
    "SPAM_HARD_THRESHOLD", "SPAM_CRITICAL_THRESHOLD",
    "DEBUG_DIAG", "DEBUG_SPAM", "ANTIEVASION_COMPACT_WORDS",
    "_MessageContext", "_normalize_text",
    "_strip_combining_marks", "_deleet", "_apply_homoglyphs_safe",
    "_strip_emoji_for_domain", "_has_hidden_chars",
    "_merge_split_urls",
    "_extract_entity_urls", "_has_link_entity",
    "_extract_url_from_button",
    "_button_is_external", "_extract_button_context",
    "_extract_vcard_urls", "_extract_venue_url",
    "_extract_poll_text",
    "_get_message_button_data", "_get_message_button_texts",
    "_get_message_analysis_text",
    "_has_domain_pattern", "_contains_link_enhanced",
    "_contains_email", "_contains_at_channel",
    "_contains_tg_scheme",
    "_has_button_link", "_extract_button_link_urls",
    "_extract_spam_words", "_count_unique_matches",
    "_count_text_urls",
    "_compute_spam_score", "_is_postbot_pattern",
    "_postbot_pattern_confidence", "_postbot_analyze_full",
    "analyze_message", "get_spam_diagnostics", "is_spam",
    "is_high_confidence_spam", "is_critical_spam",
    "should_ignore_as_low_signal",
    "_as_bool", "_env_flag", "_check_flood",
    "_cleanup_flood_tracker",
    "_flood_tracker_stats", "_flood_tracker", "_flood_lock",
    "_flood_cooldown_until",
    "_FLOOD_COOLDOWN_SEC", "_FLOOD_COOLDOWN_MAX_KEYS",
    "_invalidate_banned_words_cache", "_check_admin_in_chat",
    "_private_handler_signature_cache", "_accepts_state_arg",
    "_notify_dev_log", "_safe_delete_message",
    "_invalidate_after_channel_change",
    "_FLOOD_TRACKER_MAX_KEYS", "_FLOOD_TRACKER_STALE_SEC",
    "_FLOOD_DEFAULT_MESSAGES", "_FLOOD_DEFAULT_WINDOW",
    "_FLOOD_DEFAULT_PENALTY", "_FLOOD_DEFAULT_DURATION",
    "_BAN_WORD_MIN_LEN", "_BAN_WORD_MAX_LEN",
    "_BAN_ADD_RATE_LIMIT", "_BAN_ADD_RATE_MAX",
    "_BAN_ADD_RATE_WINDOW",
    "_DEFAULT_VIOLATION_MESSAGES",
    "_notify_delete_permission_failure", "analyze_sentiment",
    "_MULTILAYER_ENABLED", "_HAS_MULTILAYER",
    "_HAS_ASYNC_DETECTORS",
    "_SLOW_MODE_UNSUPPORTED",
    "_SLOW_MODE_AUTO",
    "analyze_message_full", "analyze_message_full_async",
    "SpamVerdict",
    "_FORCE_DELETE_BUTTON_LINKS",
    "_FORCE_DELETE_POSTBOT_FORWARDS",
    "_is_postbot_forward", "_is_postbot_channel_name",
    "_POSTBOT_CHANNEL_NAMES", "_POSTBOT_CHANNEL_IDS",
    "_POSTBOT_RAW_IDS",
    "_POSTBOT_NAME_REGEX",
    "_POSTBOT_WORD_POST_RE", "_POSTBOT_WORD_BOT_RE",
    "_normalize_tg_id",
    "_HAS_AUTO_BLOCK",
    "handle_autoblocked_command",
    "_GROUP_LOG_CHANNEL_CACHE_TTL",
    "_GROUP_LOG_CHANNEL_CACHE_MAX",
    "_GROUP_LOG_CHANNEL_CACHE_MAX_STALE",
    "_group_log_channel_cache",
    "_get_group_log_channel_cached",
    "_invalidate_group_log_cache",
    "_SEC_SETTINGS_LOCAL_TTL",
    "_SEC_SETTINGS_LOCAL_MAX",
    "_sec_settings_local_cache",
    "_invalidate_sec_settings_local",
    "_ARS_LOCAL_TTL",
    "_ARS_LOCAL_MAX",
    "_ars_local_cache",
    "_invalidate_ars_local_cache",
    "_ADMIN_CHECK_CACHE_TTL",
    "_ADMIN_CHECK_CACHE_MAX",
    "_admin_check_cache",
    "_invalidate_admin_check_cache",
    "_row_to_dict_local",
    "_prune_perf_caches",
    "_PRIVATE_SIG_CACHE_MAX",
    "_private_sig_cache_lock",
    "_ban_add_tracker", "_ban_add_lock",
    "_check_ban_add_rate",
    "_FLOOD_DEQUE_MAXLEN",
    "_run_sync_in_pool",
    "_run_sync_in_pool_available",
    "_HAS_DET_RUN_IN_POOL",
    "_HAS_DET_SHUTDOWN_EXECUTOR",
    "handle_cache_stats_command",
    "handle_db_idle_command",
    "_notify_dev_about_idle_tx",
    "_IDLE_TX_NOTIFY_COOLDOWN",
    "_idle_tx_last_notify",
    "_idle_tx_notify_lock",
    "_HAS_BWM",
    "BannedWordsManager",
    "BannedScope",
    "_bwm_contains",
    "_bwm_is_greeting",
    "_parse_channel_ref",
    "_EXTERNAL_HANDLED_STATES",
    "_get_batched_message_settings",
    "_is_dev_user",
    "_PENALTY_DURATION_OVERRIDE_CACHE",
    "_PENALTY_DURATION_OVERRIDE_TTL",
    "_PENALTY_DURATION_OVERRIDE_MAX",
    "_get_penalty_duration_override",
    "_invalidate_penalty_duration_override_cache",
    "_SPAM_ASYNC_TIMEOUT",
    "warmup_detectors_pool",
    "_invalidate_dev_log_cache",
    "_verify_bot_in_log_channel",
    "_verify_bot_in_log_channel_error_text",
    "_db_type",
    "_db_is_pg",
    "_db_is_mysql",
    "_pg_ph",
    "_ph_list",
    "_utc_now_iso",
    "_utc_now_str",
    "_prune_caches_lock",
    "_extract_username_from_schemeless_url",
    "_SCHEMELESS_TG_HOSTS_RE",
    "_columns_bg_task",
    "_do_lazy_init_columns_migration",
    "_translate_safe",
    "_TRANSLATION_CACHE",
    "_TRANSLATION_CACHE_TTL",
    "_TRANSLATION_CACHE_MAX",
    "_TRANSLATION_TIMEOUT_SEC",
    "TRANSLATION_MAX_TEXT_LENGTH",
    "_maybe_await",
    "_TEXT_SCORE_TIMEOUT_SEC",
    "_AUTOREPLY_DB_TIMEOUT_SEC",
    "_AUTOREPLY_FILE_TIMEOUT_SEC",
    "_BWM_TIMEOUT_SEC",
    "_POSTBOT_TEXT_MAX_CHARS",
    "_POSTBOT_MIN_TEXT_CHARS",
    "_TEXT_SCORE_MAX_CHARS",
    "_CONTEXT_BUILD_TIMEOUT_SEC",
    "_build_lite_context",
    "_get_bwm_executor",
    "_BWM_EXECUTOR",
    "_BWM_EXECUTOR_MAX_WORKERS",
    "_bwm_check_nonblocking",
    "_check_bot_can_delete",
    "invalidate_bot_delete_perm_cache",
    "_bot_delete_perm_cache",
    "_BOT_DELETE_PERM_TTL",
    "_BOT_DELETE_PERM_MAX",
    "warmup_banned_words_patterns",
    "_BWM_WARMUP_TIMEOUT_SEC",
]


# ═════════════════════════════════════════════════════════════════════
# LOAD BEACON — v7.18.62
# ═════════════════════════════════════════════════════════════════════

try:
    logger.info(
        "✅ handlers_message v7.18.62 loaded | "
        "BWM=%s | PRIVATE_HANDLERS=%d | "
        "external_handled=%d | "
        "routing-fallback=7-paths-deduped | "
        "SPAM-TIMEOUT=%.1fs | "
        "TRANSLATE-SAFE=on (type-aware+timeout=%.1fs+cache=%d,TTL=%.0fs,"
        "max-len=%d) | "
        "TEXT-SCORE-SAFE=on (to_thread+timeout=%.1fs,size-guard=%d) | "
        "AUTOREPLY-SAFE=on (async-run-removed+DB=%.1fs,file=%.1fs) | "
        "BWM-SAFE=on (SUBSTRING+word-boundary+timeout=2.0s,"
        "workers=%d) | "
        "PERM-AWARE-DELETE=on (cache=%.0fs, no-return-on-fail) | "
        "POSTBOT-SAFE=on (to_thread+timeout=%.1fs,max=%d) | "
        "CONTEXT-SAFE=on (to_thread+timeout=%.1fs) | "
        "LITE-FALLBACK=on (2000ch+btn+fwd, no skip) | "
        "WARMUP=available | "
        "PREWARM=skipped (SUBSTRING, no patterns) | "
        "DB-TYPE=%s | "
        "WAIT_LOG_CH=direct-handler | "
        "LOG-CHANNEL-KEY=log_channel_id (CANONICAL, unified) | "
        "detectors-compat=v4.1.3 | "
        "fixes=(v7.18.63 FIX-BWM-ANTIEVASION + "
        "v7.18.62 FIX-BWM-SUBSTRING + "
        "v7.18.61 FIX-BWM-PREWARM (no-op) + "
        "v7.18.60 FIX-PERM-AWARE-DELETE + "
        "v7.18.59 FIX-BWM-REAL-PERF + "
        "v7.18.58 FIX-BWM-COLD-CACHE + "
        "v7.18.57 FIX-BWM-ASYNC-DB-SPLIT + "
        "v7.18.56 FIX-BWM-LOOP-BLOCKING + "
        "v7.18.55 FIX-AUTOREPLY-ASYNCRUN + FIX-TRANSLATE-ASYNC-SAFE + "
        "v7.18.54 FIX-AUTOREPLY-DB-THREAD + "
        "v7.18.53 FIX-LITE-FALLBACK + "
        "v7.18.52 FIX-CONTEXT-BLOCKING + "
        "v7.18.51 FIX-POSTBOT-BLOCKING + FIX-TEXT-SCORE-SIZE-GUARD + "
        "v7.18.50 FIX-TEXT-SCORE-BLOCKING + FIX-AUTOREPLY-BLOCKING + "
        "FIX-BWM-BLOCKING + FIX-CONSTANTS + "
        "v7.18.49 FIX-TRANSLATE-BLOCKING + "
        "v7.18.48 FIX-LAG-1/2/3/4 + "
        "v7.18.47-all, v7.18.46-all, v7.18.45-all, "
        "v7.18.44-all, v7.18.43-all)",
        "yes" if _HAS_BWM else "no",
        len(MessageHandlers._PRIVATE_HANDLERS_MAP),
        len(_EXTERNAL_HANDLED_STATES),
        _SPAM_ASYNC_TIMEOUT,
        _TRANSLATION_TIMEOUT_SEC,
        _TRANSLATION_CACHE_MAX,
        _TRANSLATION_CACHE_TTL,
        TRANSLATION_MAX_TEXT_LENGTH,
        _TEXT_SCORE_TIMEOUT_SEC,
        _TEXT_SCORE_MAX_CHARS,
        _AUTOREPLY_DB_TIMEOUT_SEC,
        _AUTOREPLY_FILE_TIMEOUT_SEC,
        _BWM_EXECUTOR_MAX_WORKERS,
        _BOT_DELETE_PERM_TTL,
        _TEXT_SCORE_TIMEOUT_SEC,
        _POSTBOT_TEXT_MAX_CHARS,
        _CONTEXT_BUILD_TIMEOUT_SEC,
        _db_type(),
    )
except Exception:
    pass

# FIX-WARN-LOGGING-V5749

# FIX-VIOLATION-COUNT-V5750

# FIX-RESOLVE-PENALTY-CALL-V5782

# FIX-NONE-PENALTY-V5785
