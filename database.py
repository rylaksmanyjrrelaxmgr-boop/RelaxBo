#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
database.py - قاعدة البيانات المتكاملة (v7.7.76 — FK-DEV-SUBSCRIPTION-FIX)
================================================================================
🆕 v7.7.76 (FK-DEV-SUBSCRIPTION-FIX):

  🔴 FIX-DB40 (CRITICAL): ensure_dev_subscription
     السبب: على قاعدة بيانات جديدة (Aiven)، دالة ensure_dev_subscription
     تُدرج في subscriptions قبل وجود صف المطور في users → انتهاك
     subscriptions_user_id_fkey (Key user_id not present in users).
     على Timescale القديمة كان الصف موجوداً مسبقاً، فلم تظهر المشكلة.

     الحل: قبل إدراج الاشتراك، ننفّذ INSERT INTO users
     ... ON CONFLICT DO NOTHING (PG) / INSERT IGNORE (MySQL) /
     INSERT OR IGNORE (SQLite) داخل نفس transaction، مما يضمن
     وجود صف المطور دون التأثير على أي صف موجود.

     آمن تماماً: idempotent، لا يُعدّل بيانات موجودة، ولا يحتاج
     خطوة يدوية من المشرف.

  ✅ محفوظ من v7.7.75:
      - FIX-DB39 (serial audit على كل إقلاع)
      - FIX-DB33..DB38 (v7.7.74)
      - FIX-DB27..DB32 (v7.7.73)
      - FIX-DB23..DB26 (v7.7.72)
      - FIX-DB20..DB22 (v7.7.71)
      - FIX-DB19 (v7.7.70)
      - FIX-DB16..DB18 (v7.7.69)
      - FIX-DB11..DB15 (v7.7.68)
      - FIX-DB5..DB9 (v7.7.67)
      - FIX-MIXIN-1/2/3 (v7.7.65)
      - FIX-E1..E8 (v7.7.64)
================================================================================
"""

# =====================================================================
# 🧭 CHECKLIST (كما هو — بلا تغيير)
# =====================================================================
# [1]..[35] كما في v7.7.75
# [36] v7.7.76: FK-DEV-SUBSCRIPTION — INSERT users قبل subscriptions
# =====================================================================

import os
import sys
import json
import asyncio
import logging
import time
import sqlite3
import socket
import secrets
import re
import hashlib
import inspect
import weakref
from pathlib import Path
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from typing import (
    Dict, List, Optional, Tuple, Any, Union, AsyncGenerator,
    Callable, Awaitable, Set,
)
from contextlib import asynccontextmanager, suppress
from collections import defaultdict, deque, OrderedDict

# v5.7.32 SQL_INJECTION_FIX: column/table name validation
import re as _re_sql_fix
_COL_SQL_FIX_RE = _re_sql_fix.compile(r'^[a-zA-Z_][a-zA-Z0-9_]*$')

def _validate_col(name):
    if _COL_SQL_FIX_RE.match(str(name)):
        return name
    raise ValueError("Invalid column/table name: " + repr(name))


# =====================================================================
# 0) كشف نوع قاعدة البيانات
# =====================================================================

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DB_TYPE = "sqlite"

if DATABASE_URL:
    _URL_LOWER = DATABASE_URL.lower()
    if "postgres" in _URL_LOWER:
        DB_TYPE = "postgres"
        try:
            import asyncpg
            from asyncpg import Pool, Connection
        except ImportError:
            logging.error("❌ asyncpg غير مثبت: pip install asyncpg")
            raise
    elif "mysql" in _URL_LOWER or "mariadb" in _URL_LOWER:
        DB_TYPE = "mysql"
        try:
            import asyncmy
            from asyncmy import Pool, Connection
        except ImportError:
            logging.error("❌ asyncmy غير مثبت: pip install asyncmy")
            raise

if DB_TYPE == "sqlite":
    import aiosqlite

USE_POSTGRES = (DB_TYPE == "postgres")
USE_MYSQL = (DB_TYPE == "mysql")

# =====================================================================
# 0.0.1) AsyncMySQLError
# =====================================================================

_ASYNC_MYSQL_ERROR = None
if USE_MYSQL:
    try:
        from asyncmy.errors import MySQLError as _ASYNC_MYSQL_ERROR
    except ImportError:
        try:
            from asyncmy import MySQLError as _ASYNC_MYSQL_ERROR
        except ImportError:
            _ASYNC_MYSQL_ERROR = None

logger = logging.getLogger(__name__)
logger.info(f"📌 قاعدة البيانات: {DB_TYPE.upper()}")

if USE_MYSQL and _ASYNC_MYSQL_ERROR is None:
    logger.warning(
        "⚠️ v7.7.54 FIX-7: asyncmy.errors.MySQLError غير متاح — "
        "retry على MySQL معطّل."
    )

# =====================================================================
# 0.0) مسارات stdlib و asyncio
# =====================================================================

_ASYNCIO_DIR = ""
_STDLIB_DIR = ""
try:
    import asyncio as _asyncio_module
    _ASYNCIO_DIR = os.path.abspath(
        os.path.dirname(_asyncio_module.__file__))
except Exception:
    pass

try:
    _STDLIB_DIR = os.path.abspath(os.path.dirname(os.__file__))
except Exception:
    pass

_SITE_PACKAGES_MARKERS = (
    os.sep + "site-packages" + os.sep,
    os.sep + "dist-packages" + os.sep,
)

_INTERNAL_DB_FILES = frozenset({
    "database.py",
    "database_stats.py",
    "database_analytics.py",
    "database_groups.py",
    "database_channels_posts.py",
    "database_subscriptions.py",
    "database_tickets.py",
    "database_contests.py",
    "database_settings.py",
    "database_points.py",
    "database_backup.py",
    "database_reminders.py",
    "database_refactor_mixin.py",
    "database_caches.py",
    "database_migrations.py",
})


def _is_internal_frame(filename: str) -> bool:
    if not filename:
        return False
    try:
        full = os.path.abspath(filename)
    except Exception:
        return False
    base = os.path.basename(full)
    if base in _INTERNAL_DB_FILES:
        return True
    if _ASYNCIO_DIR:
        try:
            if os.path.commonpath([_ASYNCIO_DIR, full]) == _ASYNCIO_DIR:
                return True
        except (ValueError, TypeError):
            pass
    if _STDLIB_DIR:
        try:
            if os.path.commonpath([_STDLIB_DIR, full]) == _STDLIB_DIR:
                return True
        except (ValueError, TypeError):
            pass
    for marker in _SITE_PACKAGES_MARKERS:
        if marker in full:
            return True
    return False

# =====================================================================
# 0.1) التكوينات
# =====================================================================

try:
    from config import CONFIG, PATHS
except ImportError:
    class PATHS:
        DB = Path("data/relax.db")
        BACKUPS = Path("data/backups")
    PATHS.DB.parent.mkdir(parents=True, exist_ok=True)
    PATHS.BACKUPS.mkdir(parents=True, exist_ok=True)

    class CONFIG:
        PRIMARY_OWNER_ID = 0
        DEVELOPER_IDS = ()
        MAX_DAILY_REFERRALS = 10
        MAX_GLOBAL_BANNED_WORDS = 500

# =====================================================================
# 0.2) database_tables
# =====================================================================

try:
    from database_tables import (
        create_tables_sqlite,
        create_tables_postgres,
        create_tables_mysql,
        CURRENT_SCHEMA_VERSION,
    )
    TABLES_MODULE_AVAILABLE = True
    logger.info("✅ تم تحميل database_tables.py")
except ImportError as e:
    logging.error(f"❌ فشل استيراد database_tables.py: {e}")
    create_tables_sqlite = None
    create_tables_postgres = None
    create_tables_mysql = None
    CURRENT_SCHEMA_VERSION = 1
    TABLES_MODULE_AVAILABLE = False

# =====================================================================
# RefactorMixin
# =====================================================================

try:
    from database_refactor_mixin import (
        RefactorMixin,
        MAX_POST_FAIL_COUNT as _R_MAX_POST_FAIL_COUNT,
        DEFAULT_PUBLISH_INTERVAL_MINUTES as _R_DEFAULT_PUBLISH_INTERVAL_MINUTES,
        PUBLISH_POLLING_COMPENSATION_SECONDS as _R_PUBLISH_POLLING_COMPENSATION_SECONDS,
        EXPIRED_PENALTIES_BATCH as _R_EXPIRED_PENALTIES_BATCH,
        PENALTY_ARCHIVE_RETENTION_DAYS as _R_PENALTY_ARCHIVE_RETENTION_DAYS,
        CHANNELS_TO_PUBLISH_SQL_PG as _R_CHANNELS_TO_PUBLISH_SQL_PG,
        CHANNELS_TO_PUBLISH_SQL_PG_NO_MV as _R_CHANNELS_TO_PUBLISH_SQL_PG_NO_MV,
        CHANNELS_TO_PUBLISH_SQL_MYSQL as _R_CHANNELS_TO_PUBLISH_SQL_MYSQL,
        CHANNELS_TO_PUBLISH_SQL_SQLITE as _R_CHANNELS_TO_PUBLISH_SQL_SQLITE,
    )
    REFACTOR_MIXIN_AVAILABLE = True
    logger.info("✅ تم تحميل database_refactor_mixin.py")
except ImportError as _re:
    logger.warning(
        f"⚠️ database_refactor_mixin.py غير موجود: {_re} "
        f"— سيتم استخدام النسخة المدمجة"
    )
    class RefactorMixin:
        pass
    _R_MAX_POST_FAIL_COUNT = None
    _R_DEFAULT_PUBLISH_INTERVAL_MINUTES = None
    _R_PUBLISH_POLLING_COMPENSATION_SECONDS = None
    _R_EXPIRED_PENALTIES_BATCH = None
    _R_PENALTY_ARCHIVE_RETENTION_DAYS = None
    _R_CHANNELS_TO_PUBLISH_SQL_PG = None
    _R_CHANNELS_TO_PUBLISH_SQL_PG_NO_MV = None
    _R_CHANNELS_TO_PUBLISH_SQL_MYSQL = None
    _R_CHANNELS_TO_PUBLISH_SQL_SQLITE = None
    REFACTOR_MIXIN_AVAILABLE = False

# =====================================================================
# Mixins — FIX-MIXIN-1/3 + FIX-DB6
# =====================================================================

def _load_mixin(module_name: str, class_name: str):
    try:
        module = __import__(module_name, fromlist=[class_name])
        cls = getattr(module, class_name)

        if class_name == "AnalyticsMixin":
            if not hasattr(cls, "get_user_growth"):
                logger.error(
                    f"❌ {module_name}.{class_name} محمّل لكن "
                    f"get_user_growth مفقود من الكلاس — "
                    f"الملف موجود لكنه لا يحتوي الدالة المتوقعة"
                )
                fallback = type(
                    f"_Fallback_{module_name}_{class_name}",
                    (object,),
                    {"__module__": __name__},
                )
                return fallback, False

        logger.info(f"✅ تم تحميل {module_name}.py")
        return cls, True
    except ImportError as e:
        logger.warning(f"⚠️ {module_name}.py غير موجود: {e}")
        fallback = type(
            f"_Fallback_{module_name}_{class_name}",
            (object,),
            {"__module__": __name__},
        )
        return fallback, False
    except Exception as e:
        import traceback as _tb
        logger.error(
            f"❌ فشل تحميل {module_name}.{class_name}: "
            f"{type(e).__name__}: {e}"
        )
        logger.error(f"📋 Traceback:\n{_tb.format_exc()}")
        fallback = type(
            f"_Fallback_{module_name}_{class_name}",
            (object,),
            {"__module__": __name__},
        )
        return fallback, False


ChannelsPostsMixin, CHANNELS_POSTS_MIXIN_AVAILABLE = _load_mixin(
    "database_channels_posts", "ChannelsPostsMixin")
SubscriptionsMixin, SUBSCRIPTIONS_MIXIN_AVAILABLE = _load_mixin(
    "database_subscriptions", "SubscriptionsMixin")
GroupsMixin, GROUPS_MIXIN_AVAILABLE = _load_mixin(
    "database_groups", "GroupsMixin")
TicketsMixin, TICKETS_MIXIN_AVAILABLE = _load_mixin(
    "database_tickets", "TicketsMixin")
ContestsMixin, CONTESTS_MIXIN_AVAILABLE = _load_mixin(
    "database_contests", "ContestsMixin")
StatsMixin, STATS_MIXIN_AVAILABLE = _load_mixin(
    "database_stats", "StatsMixin")
SettingsMixin, SETTINGS_MIXIN_AVAILABLE = _load_mixin(
    "database_settings", "SettingsMixin")
PointsMixin, POINTS_MIXIN_AVAILABLE = _load_mixin(
    "database_points", "PointsMixin")
BackupMixin, BACKUP_MIXIN_AVAILABLE = _load_mixin(
    "database_backup", "BackupMixin")
RemindersMixin, REMINDERS_MIXIN_AVAILABLE = _load_mixin(
    "database_reminders", "RemindersMixin")
AnalyticsMixin, ANALYTICS_MIXIN_AVAILABLE = _load_mixin(
    "database_analytics", "AnalyticsMixin")

# =====================================================================
# Caches
# =====================================================================

try:
    from database_caches import (
        InternalQueryCache,
        SimpleCache,
        SettingsCache,
        internal_cache,
    )
    CACHES_MODULE_AVAILABLE = True
    logger.info("✅ تم تحميل database_caches.py")
except ImportError as _ce:
    logger.error(
        f"❌ database_caches.py مفقود: {_ce} "
        f"— لا يمكن المتابعة بدون caches"
    )
    raise

# =====================================================================
# MigrationsMixin
# =====================================================================

try:
    from database_migrations import (
        MigrationsMixin,
        _MIGRATIONS_TYPES,
        _compute_migrations_signature,
        _validate_column_def,
        _table_exists,
        _ALLOWED_COLUMN_TYPES,
        _ALLOWED_COL_KEYWORDS,
    )
    MIGRATIONS_MIXIN_AVAILABLE = True
    logger.info("✅ تم تحميل database_migrations.py")
except ImportError as _me:
    logger.error(
        f"❌ database_migrations.py مفقود: {_me} "
        f"— لا يمكن المتابعة بدون migrations"
    )
    raise

# =====================================================================
# cache.py
# =====================================================================

try:
    from cache import (
        user_cache, banned_words_cache, settings_cache,
        channels_cache, groups_cache, auth_cache, posts_cache,
        invalidate_user_cache, clear_all_caches,
        get_cache_stats, cache_cleanup_task,
    )
    CACHE_AVAILABLE = True
    logger.info("✅ تم تحميل cache.py")
except ImportError:
    user_cache = SimpleCache(default_ttl=60)
    banned_words_cache = SimpleCache(default_ttl=300)
    settings_cache = SettingsCache(default_ttl=600)
    channels_cache = SimpleCache(default_ttl=60)
    groups_cache = SimpleCache(default_ttl=60)
    auth_cache = SimpleCache(default_ttl=120)
    posts_cache = SimpleCache(default_ttl=30)

    async def invalidate_user_cache(user_id: int):
        try:
            await user_cache.invalidate(user_id)
            for k in (
                f"user_{user_id}", f"user_{user_id}_True",
                f"user_{user_id}_False", f"lang_{user_id}",
                f"channels_{user_id}", f"groups_{user_id}",
                f"reminder_settings_{user_id}",
                f"auto_recycle_{user_id}",
                f"auto_publish_{user_id}",
                f"user_settings_batch_{user_id}",
                f"has_active_sub_{user_id}",
                f"has_active_subscription_{user_id}",
                f"subscription_active_{user_id}",
                f"subscription_{user_id}",
                f"start_data_{user_id}",
            ):
                await internal_cache.invalidate(k)
        except Exception:
            pass

    async def clear_all_caches():
        try:
            await user_cache.clear()
            await banned_words_cache.clear()
            await settings_cache.clear()
            await channels_cache.clear()
            await groups_cache.clear()
            await auth_cache.clear()
            await posts_cache.clear()
            await internal_cache.clear()
        except Exception:
            pass

    async def get_cache_stats() -> Dict[str, Any]:
        return {
            'mode': 'fallback',
            'user_cache': await user_cache.get_stats(),
            'banned_words_cache': await banned_words_cache.get_stats(),
            'channels_cache': await channels_cache.get_stats(),
            'posts_cache': await posts_cache.get_stats(),
            'auth_cache': await auth_cache.get_stats(),
            'internal_cache': {'size': await internal_cache.get_size()},
        }

    async def cache_cleanup_task():
        while True:
            try:
                await asyncio.sleep(300)
                for cache_obj in (
                    user_cache, banned_words_cache, settings_cache,
                    channels_cache, groups_cache, auth_cache, posts_cache,
                ):
                    try:
                        keys = await cache_obj.get_keys()
                        for k in keys:
                            await cache_obj.has(k)
                    except Exception:
                        pass
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"❌ cache_cleanup_task: {e}")

    CACHE_AVAILABLE = True
    logger.warning("⚠️ cache.py غير موجود — كاش داخلي")

# =====================================================================
# ربط user_cache بـ internal_cache
# =====================================================================

_USER_CACHE_INVALIDATE_ORIG = user_cache.invalidate


async def _user_cache_invalidate_wrapper(key=None):
    try:
        await _USER_CACHE_INVALIDATE_ORIG(key)
    except Exception as e:
        logger.warning(
            f"⚠️ user_cache.invalidate original فشل: {e}")
    if key is None:
        try:
            await internal_cache.clear()
        except Exception as e:
            logger.debug(f"internal_cache.clear (wrapper): {e}")
        return
    try:
        uid = key
        for k in (
            f"user_{uid}", f"user_{uid}_True", f"user_{uid}_False",
            f"lang_{uid}", f"start_data_{uid}",
            f"user_settings_batch_{uid}",
            f"auto_publish_{uid}", f"auto_recycle_{uid}",
            f"has_active_sub_{uid}",
            f"has_active_subscription_{uid}",
            f"subscription_active_{uid}",
            f"subscription_{uid}",
        ):
            await internal_cache.invalidate(k)
    except Exception as e:
        logger.debug(f"internal_cache invalidate (wrapper): {e}")


user_cache.invalidate = _user_cache_invalidate_wrapper
logger.info("✅ v7.7.27: user_cache.invalidate ↔ internal_cache مرتبطان")

# =====================================================================
# ثوابت
# =====================================================================

MAX_POST_TEXT_LENGTH = int(os.getenv("MAX_POST_TEXT_LENGTH", "0"))
MAX_USER_LOCKS_CONFIG = int(os.getenv("MAX_USER_LOCKS", "10000"))
MAX_GROUP_LOCKS_CONFIG = int(os.getenv("MAX_GROUP_LOCKS", "5000"))
MAX_PENALTY_LOCKS_CONFIG = int(os.getenv("MAX_PENALTY_LOCKS", "5000"))
MAX_CHANNEL_LOCKS_CONFIG = int(os.getenv("MAX_CHANNEL_LOCKS", "5000"))
POSTS_BATCH_SIZE = int(os.getenv("POSTS_BATCH_SIZE", "100"))
SQLITE_POOL_SIZE = int(os.getenv("SQLITE_POOL_SIZE", "10"))
EXPLAIN_SLOW_QUERIES = (
    os.getenv("EXPLAIN_SLOW_QUERIES", "false").lower() == "true")
MAX_ACTIVE_PENALTIES_FETCH = 1000
UTC = timezone.utc

EXPIRE_PENALTIES_MAX_ITER = int(
    os.getenv("EXPIRE_PENALTIES_MAX_ITER", "10000"))

GLOBAL_CHAT_ID = -1

IMPORT_MASS_DELETE_MIN_ABSOLUTE = int(
    os.getenv("IMPORT_MASS_DELETE_MIN_ABSOLUTE", "20"))
IMPORT_MASS_DELETE_MAX_RATIO = float(
    os.getenv("IMPORT_MASS_DELETE_MAX_RATIO", "0.5"))

DB_SIZE_CACHE_TTL = float(os.getenv("DB_SIZE_CACHE_TTL", "60"))

IMPORT_MARKER_ADDED_BY = 0

MAX_SQL_IN_PARAMS = int(os.getenv("MAX_SQL_IN_PARAMS", "500"))

PG_MAX_INACTIVE_LIFETIME = float(
    os.getenv("PG_MAX_INACTIVE_LIFETIME", "300.0"))

PG_CONN_PING_IDLE_THRESHOLD = float(
    os.getenv("PG_CONN_PING_IDLE_THRESHOLD", "300.0"))

PG_CONN_PING_TIMEOUT = float(
    os.getenv("PG_CONN_PING_TIMEOUT", "2.0"))
PG_TCP_KEEPIDLE = int(os.getenv("PG_TCP_KEEPIDLE", "20"))
PG_TCP_KEEPINTVL = int(os.getenv("PG_TCP_KEEPINTVL", "5"))
PG_TCP_KEEPCNT = int(os.getenv("PG_TCP_KEEPCNT", "3"))
PG_STATEMENT_TIMEOUT_MS = int(
    os.getenv("PG_STATEMENT_TIMEOUT_MS", "8000"))
PG_IDLE_TX_TIMEOUT_MS = int(
    os.getenv("PG_IDLE_TX_TIMEOUT_MS", "30000"))
PG_COMMAND_TIMEOUT = float(os.getenv("PG_COMMAND_TIMEOUT", "10.0"))

PG_ROLLBACK_ON_RETURN_TIMEOUT = float(
    os.getenv("PG_ROLLBACK_ON_RETURN_TIMEOUT", "2.0"))

PG_STATEMENT_CACHE_SIZE = int(
    os.getenv("PG_STATEMENT_CACHE_SIZE", "100"))
PG_MAX_CACHED_STATEMENT_LIFETIME = float(
    os.getenv("PG_MAX_CACHED_STATEMENT_LIFETIME", "300.0"))

_PG_IS_POOLED = False
if USE_POSTGRES and DATABASE_URL:
    _url_low = DATABASE_URL.lower()
    if "-pooler." in _url_low or "pgbouncer" in _url_low:
        _PG_IS_POOLED = True
        logger.info(
            "ℹ️ v7.7.69: كُشف مؤشر pooled endpoint — "
            f"الحالي statement_cache_size={PG_STATEMENT_CACHE_SIZE} "
            f"(من env). إذا لاحظت أخطاء "
            f"'prepared statement does not exist'، اضبط "
            f"PG_STATEMENT_CACHE_SIZE=0 في env."
        )
    elif ":21834" in _url_low:
        logger.debug(
            "ℹ️ v7.7.69: Aiven ':21834' — "
            f"statement_cache_size={PG_STATEMENT_CACHE_SIZE} "
            f"(تجريبي: يدعم prepared statements)."
        )

IDLE_TX_AUDIT_ENABLED = (
    os.getenv("IDLE_TX_AUDIT_ENABLED", "true").lower() == "true")
IDLE_TX_AUDIT_INTERVAL_SEC = float(
    os.getenv("IDLE_TX_AUDIT_INTERVAL_SEC", "60.0"))
IDLE_TX_AUDIT_MIN_SECONDS = float(
    os.getenv("IDLE_TX_AUDIT_MIN_SECONDS", "0.0"))
IDLE_TX_AUDIT_ALERT_THRESHOLD = int(
    os.getenv("IDLE_TX_AUDIT_ALERT_THRESHOLD", "1"))
IDLE_TX_AUDIT_APP_FILTER = (
    os.getenv("IDLE_TX_AUDIT_APP_FILTER", "relax_bot").strip())
IDLE_TX_AUDIT_MAX_ITEMS = int(
    os.getenv("IDLE_TX_AUDIT_MAX_ITEMS", "50"))
IDLE_TX_AUDIT_LOG_EVERY = int(
    os.getenv("IDLE_TX_AUDIT_LOG_EVERY", "5"))
IDLE_TX_AUDIT_QUERY_TRUNCATE = int(
    os.getenv("IDLE_TX_AUDIT_QUERY_TRUNCATE", "200"))

if (REFACTOR_MIXIN_AVAILABLE
        and _R_DEFAULT_PUBLISH_INTERVAL_MINUTES is not None):
    DEFAULT_PUBLISH_INTERVAL_MINUTES = _R_DEFAULT_PUBLISH_INTERVAL_MINUTES
    PUBLISH_POLLING_COMPENSATION_SECONDS = _R_PUBLISH_POLLING_COMPENSATION_SECONDS
    MAX_POST_FAIL_COUNT = _R_MAX_POST_FAIL_COUNT
    EXPIRED_PENALTIES_BATCH = _R_EXPIRED_PENALTIES_BATCH
    PENALTY_ARCHIVE_RETENTION_DAYS = _R_PENALTY_ARCHIVE_RETENTION_DAYS
else:
    DEFAULT_PUBLISH_INTERVAL_MINUTES = 12
    PUBLISH_POLLING_COMPENSATION_SECONDS = 30
    MAX_POST_FAIL_COUNT = 3
    EXPIRED_PENALTIES_BATCH = int(
        os.getenv("EXPIRED_PENALTIES_BATCH", "500"))
    PENALTY_ARCHIVE_RETENTION_DAYS = 90

USER_CACHE_TTL = 60
LANG_CACHE_TTL = 600
SETTINGS_BATCH_CACHE_TTL = 120

SUB_CACHE_TTL = int(os.getenv("SUB_CACHE_TTL", "300"))

HEAVY_TABLES_FOR_AUTOVACUUM = (
    "posts", "subscriptions", "user_penalties", "users",
)

SMALL_TABLES_FOR_AUTOVACUUM = (
    "plans", "settings", "user_reminder_settings",
    "group_security", "user_points", "user_violations",
    "auto_replies", "bot_groups", "anonymous_admins",
    "user_warnings", "referral_rewards", "group_admins",
    "hidden_owner_groups", "hidden_admins", "user_groups_link",
    "auto_reply_settings", "last_publish", "schedule",
    "support_tickets", "bot_admins", "chat_locks", "group_rules",
)

SLOW_QUERY_FULL_STACK = (
    os.getenv("SLOW_QUERY_FULL_STACK", "true").lower() == "true")

_SERIAL_AUDIT_TABLES = (
    "admin_logs",
    "auto_blocked_sources",
    "auto_reply_settings",
    "bot_addition_log",
    "user_channels",
    "posts",
    "banned_words",
    "support_tickets",
    "referrals",
    "contests",
    "contest_participants",
    "contest_winners",
    "scheduled_posts",
    "sentiment_history",
    "plans",
    "subscriptions",
    "invoices",
    "payment_logs",
    "user_penalties",
    "gift_codes",
    "penalty_archive",
    "bot_groups",
)

KNOWN_UNIQUE_FALLBACK = {
    'users': ['user_id'],
    'user_channels': ['user_id', 'channel_id'],
    'posts': ['id'],
    'schedule': ['channel_db_id'],
    'last_publish': ['channel_db_id'],
    'bot_groups': ['chat_id'],
    'user_groups_link': ['user_id', 'chat_id'],
    'group_admins': ['chat_id', 'user_id'],
    'hidden_owner_groups': ['chat_id', 'owner_id'],
    'hidden_admins': ['chat_id', 'admin_id'],
    'anonymous_admins': ['chat_id', 'anonymous_id'],
    'group_security': ['chat_id'],
    'chat_locks': ['chat_id'],
    'banned_words': ['word', 'chat_id'],
    'auto_replies': ['chat_id', 'keyword'],
    'auto_reply_settings': ['chat_id'],
    'support_tickets': ['id'],
    'bot_admins': ['user_id'],
    'settings': ['key'],
    'referrals': ['referrer_id', 'referred_id'],
    'referral_rewards': ['user_id'],
    'user_reminder_settings': ['user_id'],
    'user_translation': ['user_id'],
    'contests': ['id'],
    'contest_participants': ['user_id', 'contest_id'],
    'contest_winners': ['id'],
    'admin_logs': ['id'],
    'user_warnings': ['user_id', 'chat_id'],
    'user_violations': ['user_id', 'chat_id'],
    'group_rules': ['chat_id'],
    'user_messages': ['user_id', 'chat_id'],
    'scheduled_posts': ['id'],
    'sentiment_history': ['id'],
    'plans': ['id'],
    'subscriptions': ['id'],
    'invoices': ['id'],
    'payment_logs': ['id'],
    'user_penalties': ['id'],
    'violation_penalties': ['chat_id', 'violation_type'],
    'gift_codes': ['id'],
    'user_points': ['user_id'],
    'schema_version': ['version'],
}

_UNIQUE_CACHE: Dict[str, List[str]] = {}
_UNIQUE_CACHE_LOCK = asyncio.Lock()

_CONFLICT_TARGET_CACHE: Dict[
    Tuple[str, Tuple[str, ...]], Optional[str]
] = {}
_CONFLICT_TARGET_CACHE_LOCK = asyncio.Lock()
_CONFLICT_TARGET_CACHE_MAX = 500

_USER_EXISTS_CACHE: Dict[int, float] = {}
_USER_EXISTS_CACHE_LOCK = asyncio.Lock()
_USER_EXISTS_CACHE_TTL = float(
    os.getenv("USER_EXISTS_CACHE_TTL", "60.0"))


def _clone_start_data(data: Dict) -> Dict:
    if not isinstance(data, dict):
        return data
    cloned = dict(data)
    for key in ("channel_info",):
        value = cloned.get(key)
        if isinstance(value, dict):
            cloned[key] = dict(value)
        elif isinstance(value, list):
            cloned[key] = list(value)
    return cloned


class _FactoryFailed(Exception):
    def __init__(self, msg: str, pool: Any):
        super().__init__(msg)
        self.pool = pool


class _MySQLCommandResult:
    """Small result for MySQL statements that do not return rows."""

    def __init__(self, rowcount: int, lastrowid: Any):
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    async def close(self):
        return None

    async def fetchone(self):
        return None

    async def fetchall(self):
        return []


class _MySQLConnectionAdapter:
    """Provide the execute() convenience used by the database mixins.

    asyncmy exposes SQL execution through cursors, unlike asyncpg and
    aiosqlite. Keep cursor() and connection lifecycle methods delegated to the
    original connection, while adapting execute()/executemany().
    """

    def __init__(self, connection):
        self._connection = connection

    def __getattr__(self, name):
        return getattr(self._connection, name)

    @staticmethod
    def _normalize_execute_params(params, extra):
        if extra:
            return ((params,) + extra) if params is not None else extra
        if params is None:
            return ()
        return params

    async def execute(self, query, params=None, *extra):
        args = self._normalize_execute_params(params, extra)
        cursor = await self._connection.cursor()
        try:
            await cursor.execute(query, args)
            if cursor.description is None:
                result = _MySQLCommandResult(
                    cursor.rowcount, cursor.lastrowid
                )
                await cursor.close()
                return result
            return cursor
        except BaseException:
            try:
                await cursor.close()
            except Exception:
                pass
            raise

    async def executemany(self, query, params_list):
        cursor = await self._connection.cursor()
        try:
            await cursor.executemany(query, params_list)
            result = _MySQLCommandResult(
                cursor.rowcount, cursor.lastrowid
            )
            await cursor.close()
            return result
        except BaseException:
            try:
                await cursor.close()
            except Exception:
                pass
            raise


async def _create_pool_with_retry(
    pool_factory: Callable[[], Awaitable[Any]],
    name: str,
    max_attempts: int = 5,
    cleanup: Optional[Callable[[Any], Awaitable[None]]] = None,
) -> Any:
    last_exc: Optional[Exception] = None
    for attempt in range(max_attempts):
        try:
            pool = await pool_factory()
            if attempt > 0:
                logger.info(f"✅ نجح الاتصال بـ {name}")
            return pool
        except _FactoryFailed as e:
            last_exc = e
            if e.pool is not None and cleanup is not None:
                try:
                    await cleanup(e.pool)
                    logger.info(f"🧹 cleanup pool جزئي لـ {name}")
                except Exception as ce:
                    logger.warning(f"⚠️ cleanup pool جزئي: {ce}")
            if attempt == max_attempts - 1:
                raise
            delay = min(2 ** attempt, 30)
            logger.warning(
                f"⚠️ {name} ({attempt + 1}/{max_attempts}): "
                f"{e} — إعادة {delay}s")
            await asyncio.sleep(delay)
        except Exception as e:
            last_exc = e
            if attempt == max_attempts - 1:
                raise
            delay = min(2 ** attempt, 30)
            logger.warning(
                f"⚠️ {name} ({attempt + 1}/{max_attempts}): "
                f"{e} — إعادة {delay}s")
            await asyncio.sleep(delay)
    if last_exc:
        raise last_exc
    raise RuntimeError(f"فشل الاتصال بـ {name}")


def _sql_get_setting_value() -> str:
    if USE_MYSQL:
        return "SELECT `value` FROM settings WHERE `key` = ? LIMIT 1"
    if USE_POSTGRES:
        return 'SELECT "value" FROM settings WHERE "key" = ? LIMIT 1'
    return "SELECT value FROM settings WHERE key = ? LIMIT 1"


_FROZENSET_WARN_SITES: Set[str] = set()
_FROZENSET_WARN_LOCK = __import__("threading").Lock()


def _normalize_params(params: Any) -> tuple:
    if params is None:
        return ()
    if isinstance(params, tuple):
        return params
    if isinstance(params, (set, frozenset)):
        try:
            frame = inspect.currentframe()
            caller = frame.f_back if frame else None
            site = "unknown"
            if caller is not None:
                site = f"{caller.f_code.co_filename}:{caller.f_lineno}"
            with _FROZENSET_WARN_LOCK:
                should_warn = site not in _FROZENSET_WARN_SITES
                if should_warn:
                    _FROZENSET_WARN_SITES.add(site)
            if should_warn:
                kind = "frozenset" if isinstance(
                    params, frozenset) else "set"
                logger.warning(
                    f"_normalize_params: {kind} → ترتيب غير مضمون. "
                    f"(site={site})")
        except Exception:
            pass
        return tuple(params)
    if isinstance(params, list):
        return tuple(params)
    if isinstance(params, dict):
        raise TypeError(
            "_normalize_params: dict غير مدعوم كحاوية معاملات. "
            "استخدم placeholders مسمّاة أو حوّل إلى tuple.")
    return (params,)


def _pg_in_transaction(conn) -> bool:
    if not USE_POSTGRES:
        return False
    try:
        return bool(conn.is_in_transaction())
    except Exception as _te:
        logger.debug(
            f"_pg_in_transaction: is_in_transaction() threw: {_te} "
            f"— نفترض True للسلامة")
        return True


def _find_values_end(query: str) -> int:
    m = re.search(r"\bVALUES\b\s*", query, re.IGNORECASE)
    if not m:
        return -1
    i = m.end()
    if i >= len(query) or query[i] != "(":
        return -1

    n = len(query)
    in_single = in_double = False
    in_line_c = in_block_c = False
    escape_next = False
    depth = 0
    j = i
    last_close = -1
    dollar_tag: Optional[str] = None

    while j < n:
        if dollar_tag is not None:
            if query.startswith(dollar_tag, j):
                j += len(dollar_tag)
                dollar_tag = None
                continue
            j += 1
            continue

        ch = query[j]
        if escape_next:
            escape_next = False
            j += 1
            continue
        if ch == "\\" and (in_single or in_double):
            escape_next = True
            j += 1
            continue
        if in_line_c:
            if ch == "\n":
                in_line_c = False
            j += 1
            continue
        if in_block_c:
            if ch == "*" and j + 1 < n and query[j + 1] == "/":
                in_block_c = False
                j += 2
                continue
            j += 1
            continue
        if not in_single and not in_double:
            if ch == "-" and j + 1 < n and query[j + 1] == "-":
                in_line_c = True
                j += 2
                continue
            if ch == "/" and j + 1 < n and query[j + 1] == "*":
                in_block_c = True
                j += 2
                continue
            if ch == "#" and USE_MYSQL:
                in_line_c = True
                j += 1
                continue
        if ch == "$" and not in_single and not in_double:
            k = j + 1
            while k < n and (query[k].isalnum() or query[k] == "_"):
                k += 1
            if k < n and query[k] == "$":
                tag = query[j:k + 1]
                if (tag == "$$"
                        or re.match(r"^\$[A-Za-z_][A-Za-z0-9_]*\$$",
                                    tag)):
                    dollar_tag = tag
                    j = k + 1
                    continue
        if ch == "'" and not in_double:
            in_single = not in_single
            j += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            j += 1
            continue
        if in_single or in_double:
            j += 1
            continue
        if ch == "(":
            depth += 1
            j += 1
            continue
        if ch == ")":
            depth -= 1
            if depth == 0:
                last_close = j + 1
            j += 1
            continue
        if depth == 0 and last_close > 0:
            if ch in " \t\n\r":
                k = j
                while k < n and query[k] in " \t\n\r":
                    k += 1
                if k < n and query[k] in ",(":
                    j += 1
                    continue
                return last_close
            elif ch == ",":
                j += 1
                continue
            elif ch == ";":
                return last_close
            else:
                return last_close
        j += 1

    return last_close if last_close > 0 else -1


def _insert_before_returning(query: str, clause: str) -> str:
    upper = query.upper()
    n = len(upper)
    in_single = in_double = False
    in_line_c = in_block_c = False
    escape_next = False
    idx = -1
    i = 0
    dollar_tag: Optional[str] = None
    while i < n:
        if dollar_tag is not None:
            if upper.startswith(dollar_tag, i):
                i += len(dollar_tag)
                dollar_tag = None
                continue
            i += 1
            continue
        ch = upper[i]
        if escape_next:
            escape_next = False
            i += 1
            continue
        if ch == "\\" and (in_single or in_double):
            escape_next = True
            i += 1
            continue
        if in_line_c:
            if ch == "\n":
                in_line_c = False
            i += 1
            continue
        if in_block_c:
            if ch == "*" and i + 1 < n and upper[i + 1] == "/":
                in_block_c = False
                i += 2
                continue
            i += 1
            continue
        if not in_single and not in_double:
            if ch == "-" and i + 1 < n and upper[i + 1] == "-":
                in_line_c = True
                i += 2
                continue
            if ch == "/" and i + 1 < n and upper[i + 1] == "*":
                in_block_c = True
                i += 2
                continue
            if ch == "#" and USE_MYSQL:
                in_line_c = True
                i += 1
                continue
            if ch == "$":
                k = i + 1
                while k < n and (upper[k].isalnum() or upper[k] == "_"):
                    k += 1
                if k < n and upper[k] == "$":
                    tag = upper[i:k + 1]
                    if (tag == "$$"
                            or re.match(r"^\$[A-Za-z_][A-Za-z0-9_]*\$$",
                                        tag)):
                        dollar_tag = tag
                        i = k + 1
                        continue
        if ch == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if in_single or in_double:
            i += 1
            continue
        if (ch in " \t\n\r"
                and i + 10 <= n
                and upper[i + 1:i + 10] == "RETURNING"
                and (i + 10 == n
                     or upper[i + 10] in " \t\n\r;(")):
            idx = i
            break
        i += 1
    if idx > 0:
        return query[:idx] + " " + clause + query[idx:]
    return query + " " + clause


def _replace_excluded_with_values(set_clause: str) -> str:
    result: List[str] = []
    i = 0
    n = len(set_clause)
    in_single = in_double = False
    in_line_c = in_block_c = False
    escape_next = False
    while i < n:
        ch = set_clause[i]
        if escape_next:
            result.append(ch)
            escape_next = False
            i += 1
            continue
        if ch == "\\" and (in_single or in_double):
            escape_next = True
            result.append(ch)
            i += 1
            continue
        if in_line_c:
            result.append(ch)
            if ch == "\n":
                in_line_c = False
            i += 1
            continue
        if in_block_c:
            result.append(ch)
            if ch == "*" and i + 1 < n and set_clause[i + 1] == "/":
                result.append("/")
                i += 2
                in_block_c = False
                continue
            i += 1
            continue
        if not in_single and not in_double:
            if ch == "-" and i + 1 < n and set_clause[i + 1] == "-":
                in_line_c = True
                result.append(ch)
                i += 1
                continue
            if ch == "/" and i + 1 < n and set_clause[i + 1] == "*":
                in_block_c = True
                result.append(ch)
                i += 1
                continue
            if ch == "#" and USE_MYSQL:
                in_line_c = True
                result.append(ch)
                i += 1
                continue
        if ch == "'" and not in_double:
            in_single = not in_single
            result.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            result.append(ch)
            i += 1
            continue
        if in_single or in_double:
            result.append(ch)
            i += 1
            continue
        if (ch in ("e", "E")
                and i + 9 <= n
                and set_clause[i:i + 9].lower() == "excluded."):
            prev_ok = (i == 0
                       or not (set_clause[i - 1].isalnum()
                               or set_clause[i - 1] == "_"))
            if prev_ok:
                j = i + 9
                k = j
                while k < n and (set_clause[k].isalnum()
                                 or set_clause[k] == "_"):
                    k += 1
                if k > j:
                    ident = set_clause[j:k]
                    result.append("VALUES({})".format(ident))
                    i = k
                    continue
        result.append(ch)
        i += 1
    return "".join(result)


async def _get_unique_columns_impl(table: str, conn) -> List[str]:
    columns = []
    existing_columns = set()
    table_existed = True
    try:
        if USE_POSTGRES:
            rows = await conn.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = $1 AND table_schema = current_schema()",
                table)
            existing_columns = {row["column_name"] for row in rows}
            if not existing_columns:
                table_existed = False
        elif USE_MYSQL:
            if not await _table_exists(conn, table):
                table_existed = False
            else:
                cursor = await conn.cursor()
                try:
                    await cursor.execute("SHOW COLUMNS FROM `{}`".format(_validate_col(table)))
                    rows = await cursor.fetchall()
                    existing_columns = {row[0] for row in rows}
                finally:
                    await cursor.close()
        else:
            cursor = await conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name=?",
                (table,))
            try:
                row = await cursor.fetchone()
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
            if row is None:
                table_existed = False
            else:
                cursor = await conn.execute("PRAGMA table_info({})".format(_validate_col(table)))
                try:
                    rows = await cursor.fetchall()
                    existing_columns = {row[1] for row in rows}
                finally:
                    try:
                        await cursor.close()
                    except Exception:
                        pass
    except Exception as e:
        logger.warning(f"⚠️ فشل أعمدة {table}: {e}")
        return KNOWN_UNIQUE_FALLBACK.get(table, ["id"])

    if not table_existed:
        return KNOWN_UNIQUE_FALLBACK.get(table, ["id"])

    try:
        if USE_POSTGRES:
            pk_rows = await conn.fetch(
                "SELECT a.attname FROM pg_index i "
                "JOIN pg_attribute a ON a.attrelid = i.indrelid "
                "AND a.attnum = ANY(i.indkey) "
                "WHERE i.indrelid = to_regclass($1) AND i.indisprimary",
                table)
            if pk_rows:
                columns = [
                    row["attname"] for row in pk_rows
                    if row["attname"] in existing_columns
                ]
            else:
                unique_rows = await conn.fetch(
                    "SELECT a.attname FROM pg_index i "
                    "JOIN pg_attribute a ON a.attrelid = i.indrelid "
                    "AND a.attnum = ANY(i.indkey) "
                    "WHERE i.indrelid = to_regclass($1) "
                    "AND i.indisunique AND NOT i.indisprimary LIMIT 1",
                    table)
                if unique_rows:
                    columns = [
                        row["attname"] for row in unique_rows
                        if row["attname"] in existing_columns
                    ]
        elif USE_MYSQL:
            cursor = await conn.cursor()
            try:
                await cursor.execute(
                    "SHOW KEYS FROM `{}` WHERE Key_name = 'PRIMARY'".format(_validate_col(table)))
                pk_rows = await cursor.fetchall()
                if pk_rows:
                    columns = [
                        row[4] for row in pk_rows
                        if row[4] in existing_columns
                    ]
                else:
                    await cursor.execute(
                        "SHOW KEYS FROM `{}` "
                        "WHERE Non_unique = 0 AND "
                        "Key_name != 'PRIMARY' LIMIT 1".format(_validate_col(table)))
                    unique_rows = await cursor.fetchall()
                    if unique_rows:
                        key_name = unique_rows[0][2]
                        await cursor.execute(
                            "SHOW KEYS FROM `" + _validate_col(table) + "` "
                            "WHERE Key_name = %s", (key_name,))
                        all_rows = await cursor.fetchall()
                        columns = [
                            row[4] for row in all_rows
                            if row[4] in existing_columns
                        ]
            finally:
                await cursor.close()
        else:
            cursor = await conn.execute("PRAGMA table_info({})".format(_validate_col(table)))
            try:
                rows = await cursor.fetchall()
                pk_columns = [
                    row[1] for row in rows
                    if row[5] == 1 and row[1] in existing_columns
                ]
                if pk_columns:
                    columns = pk_columns
                else:
                    fallback = KNOWN_UNIQUE_FALLBACK.get(table, [])
                    columns = [c for c in fallback
                               if c in existing_columns]
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
    except Exception as e:
        logger.warning(f"⚠️ فشل UNIQUE {table}: {e}")
        fallback = KNOWN_UNIQUE_FALLBACK.get(table, [])
        columns = [c for c in fallback if c in existing_columns]

    if not columns:
        columns = ["id"]
    return columns


async def _get_unique_columns(table: str, conn) -> List[str]:
    if table in _UNIQUE_CACHE:
        return _UNIQUE_CACHE[table]
    async with _UNIQUE_CACHE_LOCK:
        if table in _UNIQUE_CACHE:
            return _UNIQUE_CACHE[table]
        columns = await _get_unique_columns_impl(table, conn)
        _UNIQUE_CACHE[table] = columns
        return columns


async def _find_best_conflict_target(
    table: str, conn, insert_columns: List[str],
) -> Optional[str]:
    cache_key = (table, tuple(sorted(insert_columns)))
    if cache_key in _CONFLICT_TARGET_CACHE:
        return _CONFLICT_TARGET_CACHE[cache_key]

    result: Optional[str] = None
    insert_set = set(insert_columns)
    if USE_POSTGRES:
        try:
            rows = await conn.fetch(
                """
                SELECT i.indexname, ix.indisprimary,
                       array_agg(a.attname ORDER BY a.attnum) AS cols
                FROM pg_indexes i
                JOIN pg_class t ON t.relname = i.tablename
                                AND t.relnamespace = (
                                    SELECT oid FROM pg_namespace
                                    WHERE nspname = current_schema()
                                )
                JOIN pg_index ix ON ix.indexrelid = (
                    SELECT oid FROM pg_class
                    WHERE relname = i.indexname AND relkind = 'i'
                      AND relnamespace = (
                          SELECT oid FROM pg_namespace
                          WHERE nspname = current_schema()
                      )
                )
                JOIN pg_attribute a ON a.attrelid = t.oid
                                   AND a.attnum = ANY(ix.indkey)
                WHERE i.tablename = $1
                  AND i.schemaname = current_schema()
                  AND ix.indisunique
                GROUP BY i.indexname, ix.indisprimary
                """,
                table)
            for row in rows:
                if not row["indisprimary"]:
                    cols = list(row["cols"])
                    if cols and all(c in insert_set for c in cols):
                        result = ", ".join(cols)
                        break
            if result is None:
                for row in rows:
                    if row["indisprimary"]:
                        cols = list(row["cols"])
                        if cols and all(c in insert_set for c in cols):
                            result = ", ".join(cols)
                            break
        except Exception:
            result = None
    elif USE_MYSQL:
        result = None
    else:
        try:
            cursor = await conn.execute("PRAGMA index_list({})".format(_validate_col(table)))
            try:
                indexes = await cursor.fetchall()
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
            primary_cols = None
            unique_cols = None
            for idx in indexes:
                if idx[2] != 1:
                    continue
                is_primary = (idx[3] == "pk")
                cursor2 = await conn.execute(
                    f"PRAGMA index_info({idx[1]})")
                try:
                    cols_rows = await cursor2.fetchall()
                finally:
                    try:
                        await cursor2.close()
                    except Exception:
                        pass
                cols = [r[2] for r in cols_rows]
                if not cols:
                    continue
                if all(c in insert_set for c in cols):
                    if is_primary and primary_cols is None:
                        primary_cols = cols
                    elif not is_primary and unique_cols is None:
                        unique_cols = cols
            if unique_cols:
                result = ", ".join(unique_cols)
            elif primary_cols:
                result = ", ".join(primary_cols)
        except Exception:
            result = None

    if len(_CONFLICT_TARGET_CACHE) >= _CONFLICT_TARGET_CACHE_MAX:
        try:
            oldest_key = next(iter(_CONFLICT_TARGET_CACHE))
            _CONFLICT_TARGET_CACHE.pop(oldest_key, None)
        except (StopIteration, KeyError):
            pass
    _CONFLICT_TARGET_CACHE[cache_key] = result
    return result


def _convert_placeholders(query: str) -> str:
    if DB_TYPE == "sqlite":
        return query
    if USE_POSTGRES:
        result = []
        in_single = in_double = in_comment = in_block = False
        escape_next = False
        param_count = 0
        i = 0
        dollar_tag: Optional[str] = None
        while i < len(query):
            ch = query[i]

            if dollar_tag is not None:
                if query.startswith(dollar_tag, i):
                    result.append(dollar_tag)
                    i += len(dollar_tag)
                    dollar_tag = None
                    continue
                result.append(ch)
                i += 1
                continue

            if escape_next:
                result.append(ch)
                escape_next = False
                i += 1
                continue
            if ch == "\\" and (in_single or in_double):
                escape_next = True
                result.append(ch)
                i += 1
                continue
            if (not in_single and not in_double and not in_block
                    and ch == "-" and i + 1 < len(query)
                    and query[i + 1] == "-"):
                in_comment = True
            if in_comment:
                if ch == "\n":
                    in_comment = False
                result.append(ch)
                i += 1
                continue
            if (not in_single and not in_double and not in_comment
                    and ch == "/" and i + 1 < len(query)
                    and query[i + 1] == "*"):
                in_block = True
                result.append(ch)
                i += 1
                continue
            if in_block:
                if ch == "*" and i + 1 < len(query) and query[i + 1] == "/":
                    in_block = False
                    result.append(ch)
                    result.append(query[i + 1])
                    i += 2
                    continue
                result.append(ch)
                i += 1
                continue
            if ch == "'" and not in_double and not in_comment and not in_block:
                in_single = not in_single
                result.append(ch)
                i += 1
                continue
            if ch == '"' and not in_single and not in_comment and not in_block:
                in_double = not in_double
                result.append(ch)
                i += 1
                continue
            if (ch == "$" and not in_single and not in_double
                    and not in_comment and not in_block):
                j = i + 1
                while (j < len(query)
                       and (query[j].isalnum() or query[j] == "_")):
                    j += 1
                if j < len(query) and query[j] == "$":
                    tag = query[i:j + 1]
                    if tag == "$$" or re.match(
                            r"^\$[A-Za-z_][A-Za-z0-9_]*\$$", tag):
                        result.append(tag)
                        dollar_tag = tag
                        i = j + 1
                        continue
                j = i + 1
                while j < len(query) and query[j].isdigit():
                    j += 1
                if j > i + 1:
                    try:
                        n = int(query[i + 1:j])
                        if n > param_count:
                            param_count = n
                    except ValueError:
                        pass
                    result.append(query[i:j])
                    i = j
                    continue
            if (ch == "?" and not in_single and not in_double
                    and not in_comment and not in_block):
                param_count += 1
                result.append(f"${param_count}")
                i += 1
                continue
            result.append(ch)
            i += 1
        return "".join(result)
    elif USE_MYSQL:
        result = []
        in_single = in_double = in_comment = in_block = False
        escape_next = False
        i = 0
        while i < len(query):
            ch = query[i]
            if escape_next:
                result.append(ch)
                escape_next = False
                i += 1
                continue
            if ch == "\\" and (in_single or in_double):
                escape_next = True
                result.append(ch)
                i += 1
                continue
            if (not in_single and not in_double and not in_block
                    and ch == "-" and i + 1 < len(query)
                    and query[i + 1] == "-"):
                in_comment = True
            if (not in_single and not in_double and not in_block
                    and ch == "#"):
                in_comment = True
            if in_comment:
                if ch == "\n":
                    in_comment = False
                result.append(ch)
                i += 1
                continue
            if (not in_single and not in_double and not in_comment
                    and ch == "/" and i + 1 < len(query)
                    and query[i + 1] == "*"):
                in_block = True
                result.append(ch)
                i += 1
                continue
            if in_block:
                if ch == "*" and i + 1 < len(query) and query[i + 1] == "/":
                    in_block = False
                    result.append(ch)
                    result.append(query[i + 1])
                    i += 2
                    continue
                result.append(ch)
                i += 1
                continue
            if ch == "'" and not in_double:
                in_single = not in_single
                result.append(ch)
                i += 1
                continue
            if ch == '"' and not in_single:
                in_double = not in_double
                result.append(ch)
                i += 1
                continue
            if (ch == "?" and not in_single and not in_double
                    and not in_comment and not in_block):
                result.append("%s")
                i += 1
                continue
            result.append(ch)
            i += 1
        return "".join(result)
    return query


async def _convert_insert_or_ignore(query: str, conn=None) -> str:
    if DB_TYPE == "sqlite":
        return query
    upper_query = query.upper().lstrip()
    if not upper_query.startswith("INSERT OR IGNORE"):
        return query
    if USE_POSTGRES:
        new_query = query.replace("INSERT OR IGNORE", "INSERT", 1)
        match = re.search(
            r"INSERT\s+INTO\s+(\w+)\s*\(([^)]+)\)\s+VALUES",
            new_query, re.IGNORECASE)
        if not match:
            return _insert_before_returning(
                new_query, "ON CONFLICT DO NOTHING")
        table = match.group(1)
        columns = [c.strip() for c in match.group(2).split(",")
                   if c.strip()]
        conflict_cols = None
        if conn:
            try:
                conflict_cols = await _find_best_conflict_target(
                    table, conn, columns)
            except Exception:
                pass
        target = f" ({conflict_cols})" if conflict_cols else ""
        end_pos = _find_values_end(new_query)
        if end_pos > 0:
            new_query = (new_query[:end_pos]
                         + " ON CONFLICT{} DO NOTHING".format(target)
                         + new_query[end_pos:])
        else:
            new_query = _insert_before_returning(
                new_query, "ON CONFLICT{} DO NOTHING".format(target))
        return new_query
    elif USE_MYSQL:
        return query.replace("INSERT OR IGNORE", "INSERT IGNORE", 1)
    return query


async def _convert_insert_or_replace(query: str, conn=None) -> str:
    if DB_TYPE == "sqlite":
        return query
    upper_query = query.upper().lstrip()
    if not upper_query.startswith("INSERT OR REPLACE"):
        return query

    if USE_POSTGRES:
        new_query = query.replace("INSERT OR REPLACE", "INSERT", 1)
        match = re.search(
            r"INSERT\s+INTO\s+(\w+)\s*\(([^)]+)\)\s+VALUES",
            new_query, re.IGNORECASE)
        if not match:
            logger.error("❌ INSERT OR REPLACE بلا أعمدة")
            raise ValueError(
                "INSERT OR REPLACE requires explicit column list")
        table = match.group(1)
        columns = [c.strip() for c in match.group(2).split(",")
                   if c.strip()]
        best_cols = None
        if conn:
            try:
                best_cols = await _find_best_conflict_target(
                    table, conn, columns)
            except Exception:
                pass
        if not best_cols:
            fallback = KNOWN_UNIQUE_FALLBACK.get(table, [])
            usable = [c for c in fallback if c in columns]
            if usable:
                best_cols = ", ".join(usable)
            else:
                logger.error(f"❌ REPLACE على {table} بلا unique")
                raise ValueError(
                    "INSERT OR REPLACE on " + str(table) + " requires a unique "
                    "constraint discoverable from columns " + str(columns))
        pk_set = set(c.strip() for c in best_cols.split(","))
        set_columns = [col for col in columns if col not in pk_set]
        existing_columns: Set[str] = set()
        if conn:
            try:
                rows = await conn.fetch(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = $1 "
                    "AND table_schema = current_schema()",
                    table)
                existing_columns = {row["column_name"] for row in rows}
            except Exception:
                pass
        if existing_columns:
            set_columns = [c for c in set_columns
                           if c in existing_columns]
        if not set_columns:
            non_pk_all: List[str] = []
            if existing_columns:
                non_pk_all = [c for c in existing_columns
                              if c not in pk_set]
            if not non_pk_all:
                end_pos = _find_values_end(new_query)
                if end_pos > 0:
                    return (new_query[:end_pos]
                            + " ON CONFLICT ({}) DO NOTHING".format(best_cols)
                            + new_query[end_pos:])
                return _insert_before_returning(
                    new_query,
                    "ON CONFLICT ({}) DO NOTHING".format(best_cols))
            set_clause = ", ".join(f"{c} = DEFAULT" for c in non_pk_all)
            end_pos = _find_values_end(new_query)
            if end_pos > 0:
                return (new_query[:end_pos]
                        + " ON CONFLICT ({}) "
                          "DO UPDATE SET {}".format(best_cols, set_clause)
                        + new_query[end_pos:])
            return _insert_before_returning(
                new_query,
                "ON CONFLICT ({}) DO UPDATE SET {}".format(best_cols, set_clause))
        set_clause = ", ".join(
            [f"{col} = EXCLUDED.{col}" for col in set_columns])
        end_pos = _find_values_end(new_query)
        if end_pos > 0:
            return (new_query[:end_pos]
                    + " ON CONFLICT ({}) "
                      "DO UPDATE SET {}".format(best_cols, set_clause)
                    + new_query[end_pos:])
        return _insert_before_returning(
            new_query,
            "ON CONFLICT ({}) DO UPDATE SET {}".format(best_cols, set_clause))
    elif USE_MYSQL:
        new_query = query.replace("INSERT OR REPLACE", "INSERT", 1)
        match = re.search(
            r"INSERT\s+INTO\s+`?(\w+)`?\s*\(([^)]+)\)\s+VALUES",
            new_query, re.IGNORECASE)
        if not match:
            logger.error(
                "❌ INSERT OR REPLACE على MySQL بلا قائمة أعمدة")
            raise ValueError(
                "INSERT OR REPLACE on MySQL requires column list")
        table = match.group(1)
        columns = [c.strip().strip("`")
                   for c in match.group(2).split(",") if c.strip()]
        key_cols = KNOWN_UNIQUE_FALLBACK.get(table, [])
        if not key_cols and conn:
            try:
                key_cols = await _get_unique_columns(table, conn)
            except Exception:
                key_cols = []
        key_set = set(key_cols)
        update_cols = [c for c in columns if c not in key_set]
        if not update_cols:
            non_pk_all: List[str] = []
            if conn:
                try:
                    cursor = await conn.cursor()
                    try:
                        placeholders = ",".join(["%s"] * len(key_cols))
                        await cursor.execute(
                            "SELECT COLUMN_NAME "
                            "FROM information_schema.COLUMNS "
                            "WHERE TABLE_SCHEMA = DATABASE() "
                            f"  AND TABLE_NAME = %s "
                            f"  AND COLUMN_NAME NOT IN ({placeholders})",
                            (table, *key_cols))
                        non_pk_all = [r[0] for r in await cursor.fetchall()]
                    finally:
                        await cursor.close()
                except Exception:
                    non_pk_all = []
            if not non_pk_all:
                logger.warning(
                    f"⚠️ REPLACE على {table}: كل الأعمدة PK "
                    "→ INSERT IGNORE")
                return new_query.replace("INSERT", "INSERT IGNORE", 1)
            set_clause = ", ".join(f"`{c}` = DEFAULT"
                                   for c in non_pk_all)
            end_pos = _find_values_end(new_query)
            if end_pos > 0:
                return (new_query[:end_pos]
                        + " ON DUPLICATE KEY UPDATE {}".format(set_clause)
                        + new_query[end_pos:])
            return _insert_before_returning(
                new_query,
                "ON DUPLICATE KEY UPDATE {}".format(set_clause))
        set_clause = ", ".join(
            f"`{c}` = VALUES(`{c}`)" for c in update_cols)
        end_pos = _find_values_end(new_query)
        if end_pos > 0:
            return (new_query[:end_pos]
                    + " ON DUPLICATE KEY UPDATE {}".format(set_clause)
                    + new_query[end_pos:])
        return _insert_before_returning(
            new_query,
            "ON DUPLICATE KEY UPDATE {}".format(set_clause))
    return query


def _convert_upsert(query: str) -> str:
    if DB_TYPE == "sqlite" or USE_POSTGRES:
        return query
    if not USE_MYSQL:
        return query
    pattern = re.compile(
        r"ON\s+CONFLICT\s*\(([^)]+)\)\s+DO\s+UPDATE\s+SET\s+"
        r"(.+?)"
        r"(?=(?:\s+WHERE\b|\s+RETURNING\b|\s+ON\s+CONFLICT\b|;|$))",
        re.IGNORECASE | re.DOTALL)
    match = pattern.search(query)
    if not match:
        if "ON CONFLICT" in query.upper():
            raise ValueError(
                "_convert_upsert: ON CONFLICT لم يُطابق النمط على "
                "MySQL — الاستعلام سيسبب syntax error. "
                f"أول 200 حرف: {query[:200]!r}")
        return query
    update_set = match.group(2).strip()
    new_update_set = _replace_excluded_with_values(update_set)
    new_query = query[: match.start()].rstrip()
    tail = query[match.end():]
    tail_upper = tail.lstrip().upper()
    if tail_upper.startswith("WHERE"):
        raise ValueError("MySQL: WHERE غير مدعوم بعد ON DUPLICATE KEY")
    if tail_upper.startswith("RETURNING"):
        raise ValueError("MySQL: RETURNING غير مدعوم")
    return new_query + f" ON DUPLICATE KEY UPDATE {new_update_set}" + tail


def _adapt_params(params: tuple, query: str = "") -> tuple:
    if params is None:
        return ()
    new_params = []
    for p in params:
        if isinstance(p, datetime):
            if p.tzinfo is not None:
                try:
                    p = p.astimezone(UTC).replace(tzinfo=None)
                except Exception:
                    p = p.replace(tzinfo=None)
            new_params.append(
                p if USE_POSTGRES else p.strftime("%Y-%m-%d %H:%M:%S"))
        elif isinstance(p, bool):
            new_params.append(p if USE_POSTGRES else (1 if p else 0))
        elif isinstance(p, (bytearray, memoryview)):
            new_params.append(bytes(p))
        else:
            new_params.append(p)
    return tuple(new_params)


# =====================================================================
# TimeUtils
# =====================================================================

class TimeUtils:
    @staticmethod
    def utc_now() -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    @staticmethod
    def mecca_now() -> datetime:
        return TimeUtils.utc_now() + timedelta(hours=3)

    @staticmethod
    def utc_iso() -> str:
        return TimeUtils.utc_now().replace(tzinfo=UTC).isoformat()

    @staticmethod
    def mecca_iso() -> str:
        return TimeUtils.mecca_now().isoformat()

    @staticmethod
    def sql_iso() -> str:
        return TimeUtils.utc_now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def mecca_to_utc(dt):
        if dt is None:
            return None
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt - timedelta(hours=3)

    @staticmethod
    def utc_to_mecca(dt):
        if dt is None:
            return None
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt + timedelta(hours=3)

    @staticmethod
    def safe_parse_iso(date_str):
        if date_str is None:
            return None
        if isinstance(date_str, datetime):
            if date_str.tzinfo is not None:
                return date_str.astimezone(UTC).replace(tzinfo=None)
            return date_str
        if not isinstance(date_str, str):
            return None
        if date_str.endswith("+00:00"):
            date_str = date_str[:-6]
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                    "%Y-%m-%d"):
            try:
                return datetime.strptime(date_str, fmt)
            except ValueError:
                pass
        try:
            dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                dt = dt.astimezone(UTC).replace(tzinfo=None)
            return dt
        except (ValueError, TypeError):
            return None


def _compute_next_daily_publish_utc(
    publish_time: str,
    *,
    now_utc: Optional[datetime] = None,
    last_publish_utc: Optional[datetime] = None,
) -> datetime:
    """Return the next daily HH:MM slot in the app's Mecca (UTC+3) timezone."""
    try:
        hour_text, minute_text = str(publish_time or "").strip().split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
    except (TypeError, ValueError):
        raise ValueError("publish_time must use HH:MM format")
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("publish_time must be a valid 24-hour time")

    now = now_utc or TimeUtils.utc_now()
    local_now = TimeUtils.utc_to_mecca(now)
    candidate_local = local_now.replace(
        hour=hour, minute=minute, second=0, microsecond=0,
    )
    candidate_utc = TimeUtils.mecca_to_utc(candidate_local)
    floor_utc = now
    if last_publish_utc is not None and last_publish_utc > floor_utc:
        floor_utc = last_publish_utc
    while candidate_utc <= floor_utc:
        candidate_local += timedelta(days=1)
        candidate_utc = TimeUtils.mecca_to_utc(candidate_local)
    return candidate_utc




# =====================================================================
# 3) فئة Database
# =====================================================================

class Database(
    RefactorMixin,
    MigrationsMixin,
    ChannelsPostsMixin, SubscriptionsMixin, GroupsMixin,
    TicketsMixin, ContestsMixin, StatsMixin, SettingsMixin,
    PointsMixin, BackupMixin, RemindersMixin, AnalyticsMixin,
):
    _instance = None
    _MAX_USER_LOCKS = MAX_USER_LOCKS_CONFIG

    _DEV_PROVIDER = 'dev_bypass'
    _DEV_DURATION_DAYS = 36500

    BOOTSTRAP_DATA_VERSION = 9

    def _is_dev_user(self, user_id: int) -> bool:
        try:
            cfg = getattr(self, "CONFIG", None)
            if cfg is None:
                return False
            fn = getattr(cfg, "is_developer", None)
            if callable(fn):
                try:
                    return bool(fn(user_id))
                except Exception:
                    pass
            owner = getattr(cfg, "PRIMARY_OWNER_ID", 0) or 0
            devs = getattr(cfg, "DEVELOPER_IDS", ()) or ()
            try:
                devs = tuple(devs)
            except Exception:
                devs = ()
            return user_id == owner or user_id in devs
        except Exception as e:
            logger.debug(f"_is_dev_user: {e}")
            return False

    def _get_dev_ids(self) -> Tuple[int, ...]:
        try:
            cfg = getattr(self, "CONFIG", None)
            if cfg is None:
                return ()
            ids = set()
            owner = getattr(cfg, "PRIMARY_OWNER_ID", 0) or 0
            if owner:
                ids.add(int(owner))
            devs = getattr(cfg, "DEVELOPER_IDS", ()) or ()
            try:
                for d in devs:
                    ids.add(int(d))
            except Exception:
                pass
            return tuple(sorted(ids))
        except Exception as e:
            logger.debug(f"_get_dev_ids: {e}")
            return ()

    VALID_PENALTY_TYPES = {"mute", "ban", "restrict", "kick", "warn"}
    VALID_REPLY_TYPES = {
        "text", "photo", "video", "animation", "document",
        "sticker", "voice", "video_note",
    }

    VALID_VIOLATION_TYPES = {
        "link", "mention", "flood", "nsfw", "banned_word", "media",
        "other", "forward", "sticker", "gif", "poll", "game", "voice",
        "video_note", "photo", "video", "document", "audio", "animation",
        "spam", "delete_links", "mentions", "slow_mode",
        "delete_videos", "delete_audio", "delete_animation",
        "delete_service", "delete_documents", "delete_stickers",
        "delete_forwarded", "delete_polls", "delete_games",
        "delete_voice", "delete_video_note", "delete_photos",
        "delete_banned_words", "delete_penalty", "antiflood",
        "night_mode", "warn_penalty", "violation_penalty",
        "forwarded", "spam_score", "postbot_pattern", "poll_link",
        "at_channel", "tg_scheme", "button_link", "email",
        "vcard_url", "venue_url",
    }

    VALID_VIOLATION_SETTINGS = {
        "welcome_enabled", "goodbye_enabled",
        "auto_approve_join", "auto_reject_join",
        "max_warnings", "violation_strikes", "violation_duration",
        "violation_penalty", "violation_penalty_duration",
        "auto_penalty", "delete_penalty_duration",
        "antiflood_enabled", "night_mode_enabled", "warn_enabled",
        "max_message_length",
    }
    MAX_PENALTY_DURATION = 365 * 86400

    BIGINT_COLUMNS = [
        ("bot_groups", "log_channel_id"),
        ("anonymous_admins", "user_id"),
        ("user_penalties", "user_id"),
        ("user_penalties", "chat_id"),
        ("user_warnings", "user_id"),
        ("user_warnings", "chat_id"),
        ("admin_logs", "admin_id"),
        ("admin_logs", "target_id"),
        ("admin_logs", "chat_id"),
        ("group_admins", "user_id"),
        ("group_admins", "chat_id"),
        ("hidden_admins", "admin_id"),
        ("hidden_admins", "chat_id"),
        ("hidden_owner_groups", "owner_id"),
        ("hidden_owner_groups", "chat_id"),
        ("user_messages", "user_id"),
        ("user_messages", "chat_id"),
    ]

    COLUMN_ALIASES = {
        "delete_mentions": "mentions", "delete_mention": "mentions",
        "remove_mentions": "mentions", "mention": "mentions",
        "mentions_filter": "mentions",
        "delete_mention_messages": "mentions",
        "delete_mention_message": "mentions",
        "delete_mentions_msgs": "mentions",
        "remove_mention": "mentions",
        "remove_links": "delete_links", "links": "delete_links",
        "delete_link": "delete_links", "remove_link": "delete_links",
        "links_filter": "delete_links", "delete_urls": "delete_links",
        "remove_urls": "delete_links", "url_filter": "delete_links",
        "delete_forwarded_messages": "delete_forwarded",
        "remove_forwards": "delete_forwarded",
        "forward": "delete_forwarded",
        "forwarded": "delete_forwarded",
        "delete_forward": "delete_forwarded",
        "remove_forward": "delete_forwarded",
        "forwards": "delete_forwarded",
        "delete_forwards": "delete_forwarded",
        "remove_forwarded": "delete_forwarded",
        "delete_polls_games": "delete_polls",
        "polls": "delete_polls", "remove_polls": "delete_polls",
        "delete_poll": "delete_polls", "poll": "delete_polls",
        "delete_polls_messages": "delete_polls",
        "games": "delete_games", "remove_games": "delete_games",
        "delete_game": "delete_games", "game": "delete_games",
        "delete_service_messages": "delete_service",
        "service_messages": "delete_service",
        "remove_service": "delete_service",
        "delete_service_msg": "delete_service",
        "delete_services": "delete_service",
        "service_msg": "delete_service",
        "service_message": "delete_service",
        "delete_service_message": "delete_service",
        "voice": "delete_voice", "remove_voice": "delete_voice",
        "delete_voices": "delete_voice",
        "delete_voice_messages": "delete_voice",
        "voice_messages": "delete_voice",
        "delete_voice_msg": "delete_voice",
        "remove_voice_messages": "delete_voice",
        "video_note": "delete_video_note",
        "delete_video_notes": "delete_video_note",
        "remove_video_note": "delete_video_note",
        "delete_videonote": "delete_video_note",
        "video_notes": "delete_video_note",
        "videonote": "delete_video_note",
        "remove_videonote": "delete_video_note",
        "delete_photo": "delete_photos",
        "photos": "delete_photos",
        "remove_photos": "delete_photos",
        "delete_photo_msg": "delete_photos",
        "photo": "delete_photos",
        "delete_photo_messages": "delete_photos",
        "remove_photo": "delete_photos",
        "delete_video": "delete_videos",
        "videos": "delete_videos", "remove_videos": "delete_videos",
        "video": "delete_videos",
        "delete_video_messages": "delete_videos",
        "remove_video": "delete_videos",
        "delete_audios": "delete_audio", "audios": "delete_audio",
        "remove_audio": "delete_audio", "audio": "delete_audio",
        "delete_audio_messages": "delete_audio",
        "delete_audio_msg": "delete_audio",
        "delete_gifs": "delete_animation",
        "gifs": "delete_animation",
        "gif": "delete_animation",
        "remove_gif": "delete_animation",
        "animation": "delete_animation",
        "animations": "delete_animation",
        "remove_animation": "delete_animation",
        "delete_document": "delete_documents",
        "documents": "delete_documents",
        "remove_documents": "delete_documents",
        "document": "delete_documents",
        "delete_document_messages": "delete_documents",
        "delete_doc": "delete_documents",
        "docs": "delete_documents",
        "delete_sticker": "delete_stickers",
        "stickers": "delete_stickers",
        "remove_stickers": "delete_stickers",
        "sticker": "delete_stickers",
        "delete_sticker_messages": "delete_stickers",
        "anti_flood": "antiflood_enabled",
        "flood": "antiflood_enabled",
        "antiflood": "antiflood_enabled",
        "flood_protection": "antiflood_enabled",
        "anti_flood_enabled": "antiflood_enabled",
        "anti_flood_protection": "antiflood_enabled",
        "nightmode": "night_mode_enabled",
        "night_mode": "night_mode_enabled",
        "night": "night_mode_enabled",
        "night_mode_active": "night_mode_enabled",
        "night_start": "night_mode_start",
        "night_end": "night_mode_end",
        "night_mode_begin": "night_mode_start",
        "night_mode_finish": "night_mode_end",
        "start_night": "night_mode_start",
        "end_night": "night_mode_end",
        "warnings": "warn_enabled",
        "warn_system": "warn_enabled",
        "warning": "warn_enabled",
        "warnings_enabled": "warn_enabled",
        "warn": "warn_enabled",
        "warning_system": "warn_enabled",
        "welcome": "welcome_enabled",
        "welcome_message": "welcome_text",
        "welcome_msg": "welcome_text",
        "goodbye": "goodbye_enabled",
        "goodbye_message": "goodbye_text",
        "goodbye_msg": "goodbye_text",
        "auto_approve": "auto_approve_join",
        "auto_reject": "auto_reject_join",
        "approve_join": "auto_approve_join",
        "reject_join": "auto_reject_join",
        "auto_approve_enabled": "auto_approve_join",
        "auto_reject_enabled": "auto_reject_join",
        "slowmode": "slow_mode",
        "slow_mode_sec": "slow_mode_seconds",
        "slowmode_seconds": "slow_mode_seconds",
        "slow_mode_secs": "slow_mode_seconds",
        "nsfw": "nsfw_enabled",
        "nsfw_protection": "nsfw_enabled",
        "nsfw_filter_enabled": "nsfw_enabled",
        "antiflood_messages_count": "antiflood_messages",
        "antiflood_seconds_window": "antiflood_seconds",
        "antiflood_window": "antiflood_seconds",
        "message_length": "max_message_length",
        "max_length": "max_message_length",
        "message_max_length": "max_message_length",
        "auto_penalty_enabled": "auto_penalty",
        "delete_penalty_enabled": "delete_penalty",
        "delete_message_enabled": "delete_penalty",
        "violation_action": "violation_strikes",
        "violations_enabled": "violation_strikes",
    }

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._singleton_init_done = False
        return cls._instance

    def __init__(self):
        if getattr(self, "_singleton_init_done", False):
            return
        try:
            self._pool = None
            self._sqlite_queue = None
            self._sqlite_pool_size = SQLITE_POOL_SIZE
            self._initialized = False
            self._closing = False
            self._closed = False

            self._lock = asyncio.Lock()
            self._lifecycle_lock = asyncio.Lock()
            self._bootstrap_lock = asyncio.Lock()
            self._recover_lock = asyncio.Lock()

            self._db_type = DB_TYPE
            self._max_connections = max(20, int(os.getenv("DB_POOL_SIZE", "20")))
            self._min_connections = int(os.getenv("DB_POOL_MIN_SIZE", "2"))
            self._connection_timeout = int(os.getenv("DB_TIMEOUT", "10"))

            self._cleanup_task = None
            self._secondary_index_task = None
            self._cache_cleanup_task = None

            self._idle_tx_audit_task = None
            self._idle_tx_audit_lock = asyncio.Lock()
            self._idle_tx_audit_iteration = 0
            self._idle_tx_audit_last_count = 0
            self._idle_tx_audit_alert_count = 0
            self._idle_tx_audit_last_report: Dict[str, Any] = {}
            self._idle_tx_audit_started_mono: float = 0.0

            self._bg_tasks: Set[asyncio.Task] = set()

            self._sqlite_creation_lock = asyncio.Lock()
            self._sqlite_open_count = 0
            self._sqlite_count_lock = asyncio.Lock()
            self._sqlite_alive_check_interval = 30.0

            try:
                self._active_sqlite_conns = weakref.WeakSet()
                self._use_weakset = True
            except Exception:
                self._active_sqlite_conns = set()
                self._use_weakset = False

            try:
                self._sqlite_alive_ts = weakref.WeakKeyDictionary()
                self._use_alive_cache = True
            except Exception:
                self._sqlite_alive_ts = None
                self._use_alive_cache = False

            self._alive_cache_warned = False
            self._pool_none_warned = False
            self._recovering_pool = False
            self._autovacuum_tuned = False

            self._tcp_keepalive_applied = False

            self._in_bootstrap_tx = False
            self._pending_secondary_indexes: List[
                Tuple[str, str, str]] = []

            self._user_locks: "OrderedDict[int, asyncio.Lock]" = OrderedDict()
            self._channel_locks: "OrderedDict[int, asyncio.Lock]" = OrderedDict()
            self._user_locks_last_access: Dict[int, float] = {}
            self._user_locks_lock = asyncio.Lock()
            self._channel_locks_lock = asyncio.Lock()
            self._channel_locks_last_access = {}
            self._MAX_CHANNEL_LOCKS = MAX_CHANNEL_LOCKS_CONFIG
            self._group_locks: "OrderedDict[int, asyncio.Lock]" = OrderedDict()
            self._group_locks_last_access = {}
            self._group_locks_lock = asyncio.Lock()
            self._MAX_GROUP_LOCKS = MAX_GROUP_LOCKS_CONFIG
            self._penalty_locks: "OrderedDict[Tuple[int, int], asyncio.Lock]" = \
                OrderedDict()
            self._penalty_locks_last_access: Dict[Tuple[int, int], float] = {}
            self._penalty_locks_lock = asyncio.Lock()
            self._MAX_PENALTY_LOCKS = MAX_PENALTY_LOCKS_CONFIG
            self._overflow_penalty_lock = asyncio.Lock()
            self._overflow_lock_warned = False
            self._overflow_user_lock_warned = False

            self._backup_lock = asyncio.Lock()
            self._slow_query_log_threshold = float(
                os.getenv("SLOW_QUERY_LOG_THRESHOLD", "0.2"))
            self._max_post_text_length = MAX_POST_TEXT_LENGTH
            self._posts_batch_size = POSTS_BATCH_SIZE
            self._explain_slow_queries = EXPLAIN_SLOW_QUERIES
            self._query_timeout = self._connection_timeout * 2
            self._commit_timeout = 30
            self.DB_TYPE = DB_TYPE
            self.USE_POSTGRES = USE_POSTGRES
            self.USE_MYSQL = USE_MYSQL
            self.TimeUtils = TimeUtils
            self.internal_cache = internal_cache
            self.CACHE_AVAILABLE = CACHE_AVAILABLE
            self.banned_words_cache = banned_words_cache
            self.settings_cache = settings_cache
            self.groups_cache = groups_cache
            self.auth_cache = auth_cache
            self.posts_cache = posts_cache
            self.CONFIG = CONFIG
            self.PATHS = PATHS
            self.DATABASE_URL = DATABASE_URL

            self._banned_words_local_cache = {}
            self._global_banned_words_cache: List[str] = []
            self._global_banned_words_loaded = False
            self._global_words_lock = asyncio.Lock()

            self._banned_words_cache: Dict[int, List[str]] = {}
            self._banned_words_cache_time: Dict[int, float] = {}
            self._banned_words_cache_ttl: float = float(
                os.getenv("BANNED_WORDS_CACHE_TTL", "60"))
            self._banned_words_cache_lock = asyncio.Lock()

            self._SLOW_QUERIES_MAX = 100
            self._slow_queries_log: deque = deque(
                maxlen=self._SLOW_QUERIES_MAX)
            self._slow_queries_lock = asyncio.Lock()

            self._mv_refresh_lock = asyncio.Lock()
            self._mv_last_refresh_mono: float = 0.0
            self._mv_refresh_cooldown = float(
                os.getenv("MV_REFRESH_COOLDOWN", "3600"))
            self._mv_available = False

            self._group_security_columns_cache: Optional[set] = None
            self._gsc_columns_lock = asyncio.Lock()

            self._db_size_kb_cache: Optional[float] = None
            self._db_size_kb_cache_ts: float = 0.0
            self._db_size_kb_lock = asyncio.Lock()

            self._dev_subscription_ensured = False
            self._serial_audit_done = False

            try:
                self._conn_last_used = weakref.WeakKeyDictionary()
                self._use_weak_conn_cache = True
            except Exception:
                self._conn_last_used = {}
                self._use_weak_conn_cache = False
            self._conn_used_lock = asyncio.Lock()

            self._singleton_init_done = True
        except Exception:
            self._singleton_init_done = False
            raise

    # ═════════════════════════════════════════════════════════════════
    # (بقية الدوال 100% كما في v7.7.75 — بلا أي تغيير)
    # ═════════════════════════════════════════════════════════════════

    def _get_caller_info_fast(self) -> Dict[str, Any]:
        empty: Dict[str, Any] = {
            'file': '?', 'line': 0, 'func': '?', 'stack': [],
        }
        try:
            frame = sys._getframe(2)
            hops = 0
            while frame is not None and hops < 30:
                fn = frame.f_code.co_filename
                if not _is_internal_frame(fn):
                    return {
                        'file': os.path.basename(fn),
                        'line': frame.f_lineno,
                        'func': frame.f_code.co_name,
                        'stack': [],
                    }
                frame = frame.f_back
                hops += 1
            return empty
        except Exception as e:
            logger.debug(f"_get_caller_info_fast: {e}")
            return empty

    def _get_caller_info(self, skip_frames: int = 0) -> Dict[str, Any]:
        if not SLOW_QUERY_FULL_STACK:
            return self._get_caller_info_fast()
        try:
            stack = inspect.stack(context=0)
            result: Dict[str, Any] = {
                'file': '?', 'line': 0, 'func': '?', 'stack': [],
            }
            external: List[Any] = []
            for fi in stack:
                if _is_internal_frame(fi.filename):
                    continue
                external.append(fi)
            if not external:
                return result
            try:
                skip_n = max(0, int(skip_frames))
            except (TypeError, ValueError):
                skip_n = 0
            selected = external[skip_n:]
            if not selected:
                selected = external[:1]
            top = selected[0]
            result['file'] = os.path.basename(top.filename)
            result['line'] = top.lineno
            result['func'] = top.function
            for fr in selected[:3]:
                result['stack'].append({
                    'file': os.path.basename(fr.filename),
                    'line': fr.lineno,
                    'func': fr.function,
                })
            return result
        except Exception as e:
            logger.debug(f"_get_caller_info: {e}")
            return {'file': '?', 'line': 0, 'func': '?', 'stack': []}

    async def get_slow_queries_report(
        self, limit: int = 20,
    ) -> List[Dict[str, Any]]:
        try:
            async with self._slow_queries_lock:
                items = list(self._slow_queries_log)
            items = items[-limit:] if limit > 0 else items
            items.reverse()
            return items
        except Exception as e:
            logger.warning(f"⚠️ get_slow_queries_report: {e}")
            return []

    get_slow_queries = get_slow_queries_report

    async def clear_slow_queries_log(self) -> int:
        try:
            async with self._slow_queries_lock:
                count = len(self._slow_queries_log)
                self._slow_queries_log.clear()
            return count
        except Exception as e:
            logger.warning(f"⚠️ clear_slow_queries_log: {e}")
            return 0

    async def audit_idle_in_transactions(
        self,
        min_seconds: Optional[float] = None,
        app_filter: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        if not USE_POSTGRES:
            return {
                "count": 0, "items": [], "warning": None,
                "by_app": {}, "min_seconds_used": 0.0,
                "app_filter": app_filter, "app_matches": 0,
                "total_idle_tx": 0,
            }
        if min_seconds is None:
            min_seconds = IDLE_TX_AUDIT_MIN_SECONDS
        if app_filter is None:
            app_filter = IDLE_TX_AUDIT_APP_FILTER or None
        if limit is None:
            limit = IDLE_TX_AUDIT_MAX_ITEMS
        min_seconds = max(0.0, float(min_seconds))
        limit = max(1, min(int(limit), 500))
        where_clauses = [
            "state = 'idle in transaction'",
            "pid <> pg_backend_pid()",
            "EXTRACT(EPOCH FROM (now() - state_change)) >= $1",
        ]
        params: List[Any] = [min_seconds]
        if app_filter:
            where_clauses.append("application_name = $2")
            params.append(app_filter)
        query = f"""
            SELECT pid,
                   usename,
                   application_name,
                   COALESCE(client_addr::text, 'local') AS client,
                   EXTRACT(EPOCH FROM (now() - state_change))::bigint
                       AS idle_sec,
                   EXTRACT(EPOCH FROM (now() - xact_start))::bigint
                       AS tx_age_sec,
                   backend_xmin::text AS backend_xmin,
                   backend_xid::text  AS backend_xid,
                   substring(query, 1, {IDLE_TX_AUDIT_QUERY_TRUNCATE})
                       AS query
            FROM pg_stat_activity
            WHERE {" AND ".join(where_clauses)}
            ORDER BY state_change ASC
            LIMIT {limit}
        """
        items: List[Dict[str, Any]] = []
        by_app: Dict[str, int] = {}
        try:
            rows = await self.fetchall(query, tuple(params))
            for r in rows or []:
                app = (r.get("application_name") or "?")[:40]
                by_app[app] = by_app.get(app, 0) + 1
                items.append({
                    "pid": int(r.get("pid") or 0),
                    "user": r.get("usename"),
                    "app": app,
                    "client": r.get("client"),
                    "idle_sec": int(r.get("idle_sec") or 0),
                    "tx_age_sec": int(r.get("tx_age_sec") or 0),
                    "backend_xmin": r.get("backend_xmin"),
                    "backend_xid": r.get("backend_xid"),
                    "query": (r.get("query") or "").strip(),
                })
        except Exception as exc:
            logger.warning(
                f"audit_idle_in_transactions query: {exc}")
            return {
                "count": 0, "items": [],
                "warning": f"query_failed: {exc}", "by_app": {},
                "min_seconds_used": min_seconds,
                "app_filter": app_filter,
                "app_matches": 0, "total_idle_tx": 0,
            }
        total_idle_tx = len(items)
        if app_filter:
            try:
                total_row = await self.fetchval(
                    "SELECT COUNT(*)::int FROM pg_stat_activity "
                    "WHERE state = 'idle in transaction' "
                    "  AND pid <> pg_backend_pid() "
                    "  AND EXTRACT(EPOCH FROM (now() - state_change)) >= $1",
                    (min_seconds,), default=0)
                total_idle_tx = int(total_row or 0)
            except Exception as _te:
                logger.debug(f"total idle-tx count: {_te}")
        app_matches = by_app.get(app_filter, 0) if app_filter else 0
        warning: Optional[str] = None
        if items:
            if app_matches:
                warning = (
                    f"🔴 {app_matches} اتصال idle-in-tx من "
                    f"'{app_filter}' — راجع database.py v7.7.61 "
                    f"(TX-1..TX-4)")
            else:
                warning = (
                    f"🟡 {len(items)} اتصال idle-in-tx من "
                    f"تطبيقات أخرى")
        return {
            "count": len(items), "items": items, "warning": warning,
            "by_app": by_app, "min_seconds_used": min_seconds,
            "app_filter": app_filter, "app_matches": app_matches,
            "total_idle_tx": total_idle_tx,
        }

    async def _auto_audit_idle_tx(self) -> None:
        if not USE_POSTGRES or not IDLE_TX_AUDIT_ENABLED:
            return
        self._idle_tx_audit_started_mono = time.monotonic()
        interval = max(5.0, float(IDLE_TX_AUDIT_INTERVAL_SEC))
        logger.info(
            f"🔍 v7.7.62: idle-tx audit task started "
            f"(interval={interval:.0f}s, "
            f"alert_threshold={IDLE_TX_AUDIT_ALERT_THRESHOLD}, "
            f"app_filter={IDLE_TX_AUDIT_APP_FILTER!r})")
        while True:
            try:
                await asyncio.sleep(interval)
                if self._closing or self._closed:
                    break
                async with self._idle_tx_audit_lock:
                    self._idle_tx_audit_iteration += 1
                    iteration = self._idle_tx_audit_iteration
                    try:
                        report = await self.audit_idle_in_transactions()
                    except Exception as qe:
                        logger.warning(
                            f"⚠️ idle-tx audit query "
                            f"(#{iteration}): {qe}")
                        continue
                    count = int(report.get("count") or 0)
                    app_matches = int(report.get("app_matches") or 0)
                    self._idle_tx_audit_last_count = count
                    self._idle_tx_audit_last_report = report
                    if count >= IDLE_TX_AUDIT_ALERT_THRESHOLD:
                        self._idle_tx_audit_alert_count += 1
                        by_app_str = ", ".join(
                            f"{k}={v}"
                            for k, v in sorted(
                                report.get("by_app", {}).items(),
                                key=lambda x: -x[1]))
                        logger.warning(
                            f"🔴 v7.7.62 idle-tx ALERT #{iteration}: "
                            f"count={count} "
                            f"(ours={app_matches}, "
                            f"total_idle_tx="
                            f"{report.get('total_idle_tx', 0)}) "
                            f"by_app=[{by_app_str}]")
                        log_every = max(1, int(IDLE_TX_AUDIT_LOG_EVERY))
                        if self._idle_tx_audit_alert_count % log_every == 1:
                            items = report.get("items") or []
                            for it in items[:5]:
                                logger.warning(
                                    f"   • pid={it.get('pid')} "
                                    f"app={it.get('app')!r} "
                                    f"idle={it.get('idle_sec')}s "
                                    f"tx_age={it.get('tx_age_sec')}s "
                                    f"xmin={it.get('backend_xmin')} "
                                    f"query="
                                    f"{_truncate_sql(it.get('query'), 120)!r}")
                        if app_matches:
                            logger.error(
                                f"🚨 v7.7.62: {app_matches} اتصال من "
                                f"'{IDLE_TX_AUDIT_APP_FILTER}' "
                                f"— راجع database.py v7.7.61")
                    else:
                        if iteration % 10 == 0:
                            logger.debug(
                                f"✅ v7.7.62 idle-tx audit "
                                f"#{iteration}: clean (count=0)")
            except asyncio.CancelledError:
                logger.info("🛑 idle-tx audit task cancelled")
                break
            except Exception as e:
                logger.error(
                    f"❌ _auto_audit_idle_tx loop: {e}",
                    exc_info=True)
                try:
                    await asyncio.sleep(min(30.0, interval))
                except asyncio.CancelledError:
                    break

    async def get_idle_tx_audit_status(self) -> Dict[str, Any]:
        running = (
            self._idle_tx_audit_task is not None
            and not self._idle_tx_audit_task.done())
        uptime = 0.0
        if self._idle_tx_audit_started_mono > 0:
            uptime = max(
                0.0,
                time.monotonic() - self._idle_tx_audit_started_mono)
        return {
            "enabled": bool(IDLE_TX_AUDIT_ENABLED and USE_POSTGRES),
            "running": running,
            "interval_sec": IDLE_TX_AUDIT_INTERVAL_SEC,
            "min_seconds": IDLE_TX_AUDIT_MIN_SECONDS,
            "alert_threshold": IDLE_TX_AUDIT_ALERT_THRESHOLD,
            "app_filter": IDLE_TX_AUDIT_APP_FILTER,
            "max_items": IDLE_TX_AUDIT_MAX_ITEMS,
            "log_every": IDLE_TX_AUDIT_LOG_EVERY,
            "iterations": self._idle_tx_audit_iteration,
            "alert_count": self._idle_tx_audit_alert_count,
            "last_count": self._idle_tx_audit_last_count,
            "last_report": dict(self._idle_tx_audit_last_report),
            "uptime_sec": round(uptime, 1),
        }

    async def get_dev_log_channel(self) -> str:
        try:
            if hasattr(self, 'get_setting'):
                value = await self.get_setting(
                    'dev_log_channel', default='')
                return str(value).strip() if value else ''
        except Exception as e:
            logger.debug(f"get_setting(dev_log_channel): {e}")
        try:
            row = await self.fetchone(
                _sql_get_setting_value(), ("dev_log_channel",))
            if row:
                if hasattr(row, 'get'):
                    value = row.get('value')
                elif isinstance(row, (list, tuple)) and len(row) > 0:
                    value = row[0]
                else:
                    value = None
                return str(value).strip() if value else ''
        except Exception as e:
            logger.debug(f"query dev_log_channel: {e}")
        return ''

    async def set_dev_log_channel(self, value: str) -> bool:
        value = (value or '').strip()
        try:
            async with self.transaction() as conn:
                await self._upsert_setting(
                    conn, 'dev_log_channel', value)
            try:
                await internal_cache.invalidate('dev_log_channel')
                await internal_cache.invalidate(
                    'setting_dev_log_channel')
            except Exception:
                pass
            return True
        except Exception as e:
            logger.warning("set_dev_log_channel: " + str(e))
            return False

    async def get_db_size_kb(self) -> float:
        now = time.monotonic()
        if (self._db_size_kb_cache is not None
                and now - self._db_size_kb_cache_ts < DB_SIZE_CACHE_TTL):
            return self._db_size_kb_cache
        async with self._db_size_kb_lock:
            now = time.monotonic()
            if (self._db_size_kb_cache is not None
                    and now - self._db_size_kb_cache_ts < DB_SIZE_CACHE_TTL):
                return self._db_size_kb_cache
            value = 0.0
            try:
                if USE_POSTGRES:
                    size_bytes = await self.fetchval(
                        "SELECT pg_database_size(current_database())",
                        default=0)
                    if size_bytes:
                        value = round(float(size_bytes) / 1024.0, 2)
                elif USE_MYSQL:
                    size_bytes = await self.fetchval(
                        "SELECT SUM(data_length + index_length) "
                        "FROM information_schema.tables "
                        "WHERE table_schema = DATABASE()",
                        default=0)
                    if size_bytes:
                        value = round(float(size_bytes) / 1024.0, 2)
                else:
                    page_count = await self.fetchval(
                        "PRAGMA page_count", default=0)
                    page_size = await self.fetchval(
                        "PRAGMA page_size", default=0)
                    if page_count and page_size:
                        value = round(
                            (int(page_count) * int(page_size)) / 1024.0, 2)
            except Exception as e:
                logger.warning(f"⚠️ get_db_size_kb: {e}")
                return 0.0
            self._db_size_kb_cache = value
            self._db_size_kb_cache_ts = now
            return value

    async def get_pool_stats(self) -> Dict[str, Any]:
        if not (USE_POSTGRES or USE_MYSQL):
            return {"type": "sqlite_or_other"}
        pool = self._pool
        if pool is None:
            return {"type": "none", "error": "pool_is_none"}
        try:
            max_size = (pool.get_max_size()
                        if hasattr(pool, 'get_max_size') else None)
            current_size = (pool.get_size()
                            if hasattr(pool, 'get_size') else None)
            idle_size = (pool.get_idle_size()
                         if hasattr(pool, 'get_idle_size') else None)
            if max_size is None:
                max_size = getattr(pool, 'maxsize', None)
            if current_size is None:
                current_size = getattr(pool, 'size', None)
            if idle_size is None:
                idle_size = getattr(pool, 'freesize', None)
            if max_size is None or current_size is None:
                return {"type": "unknown"}
            if idle_size is None:
                idle_size = 0
            in_use = max(0, current_size - idle_size)
            util = (round((in_use / max_size) * 100, 1)
                    if max_size > 0 else 0.0)
            return {
                "type": "postgres" if USE_POSTGRES else "mysql",
                "max_size": max_size, "current_size": current_size,
                "idle_size": idle_size, "in_use": in_use,
                "utilization_pct": util,
            }
        except Exception as e:
            return {"type": "error", "message": str(e)}

    async def _pg_pool_factory(self):
        try:
            create_kwargs: Dict[str, Any] = {
                "min_size": max(10, self._min_connections),
                "max_size": self._max_connections,
                "max_inactive_connection_lifetime": PG_MAX_INACTIVE_LIFETIME,
                "command_timeout": PG_COMMAND_TIMEOUT,
                "init": self._pg_init_connection,
                "server_settings": {
                    "application_name": "relax_bot",
                    "synchronous_commit": "off",
                    "timezone": "UTC",
                    "tcp_keepalives_idle": str(PG_TCP_KEEPIDLE),
                    "tcp_keepalives_interval": str(PG_TCP_KEEPINTVL),
                    "tcp_keepalives_count": str(PG_TCP_KEEPCNT),
                    "statement_timeout": str(PG_STATEMENT_TIMEOUT_MS),
                    "idle_in_transaction_session_timeout": str(
                        PG_IDLE_TX_TIMEOUT_MS),
                },
            }
            try:
                create_kwargs["statement_cache_size"] = int(
                    PG_STATEMENT_CACHE_SIZE)
                create_kwargs["max_cached_statement_lifetime"] = float(
                    PG_MAX_CACHED_STATEMENT_LIFETIME)
            except TypeError as _tce:
                logger.warning(
                    "⚠️ v7.7.69: asyncpg لا يدعم "
                    "statement_cache_size في create_pool: %s",
                    _tce)
            pool = await asyncpg.create_pool(DATABASE_URL, **create_kwargs)
            return pool
        except Exception as e:
            raise _FactoryFailed(
                f"PG pool creation failed: {e}", None) from e

    async def _pg_pool_cleanup(self, pool) -> None:
        if pool is None:
            return
        try:
            await pool.close()
        except Exception as e:
            logger.debug(f"_pg_pool_cleanup: {e}")

    async def _mysql_pool_factory(self):
        try:
            pool = await asyncmy.create_pool(
                host=os.getenv("MYSQL_HOST", "localhost"),
                port=int(os.getenv("MYSQL_PORT", "3306")),
                user=os.getenv("MYSQL_USER", "root"),
                password=os.getenv("MYSQL_PASSWORD", ""),
                db=os.getenv("MYSQL_DB", "relax_bot"),
                minsize=self._min_connections,
                maxsize=self._max_connections,
                pool_recycle=1800,
                charset="utf8mb4",
                use_unicode=True,
                autocommit=False)
            return pool
        except Exception as e:
            raise _FactoryFailed(
                f"MySQL pool creation failed: {e}", None) from e

    async def _mysql_pool_cleanup(self, pool) -> None:
        if pool is None:
            return
        try:
            pool.close()
            await pool.wait_closed()
        except Exception as e:
            logger.debug(f"_mysql_pool_cleanup: {e}")

    async def _sqlite_pool_factory(self):
        conn = await self._create_sqlite_connection()
        if conn is None:
            raise _FactoryFailed(
                "SQLite connection creation failed", None)
        return conn

    async def vacuum(self, table: str) -> None:
        if DB_TYPE == "sqlite":
            try:
                await self.execute("VACUUM")
                logger.debug("🧹 SQLite VACUUM مكتمل")
            except Exception as e:
                logger.debug(f"⚠️ SQLite VACUUM: {e}")
            return
        if USE_MYSQL:
            if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", table):
                logger.error(
                    f"❌ vacuum: اسم جدول غير صالح: {table!r}")
                return
            try:
                await self.execute(f"OPTIMIZE TABLE `{table}`")
                logger.debug(f"🧹 MySQL OPTIMIZE {table}")
            except Exception as e:
                logger.debug(f"⚠️ MySQL OPTIMIZE {table}: {e}")
            return
        if not USE_POSTGRES:
            return
        if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", table):
            logger.error(f"❌ vacuum: اسم جدول غير صالح: {table!r}")
            return
        pool = self._pool
        if pool is None:
            raise RuntimeError(
                "PG pool is None — لا يمكن VACUUM {}".format(_validate_col(table)))
        vacuum_timeout = float(os.getenv("VACUUM_TIMEOUT", "300"))
        conn = await asyncio.wait_for(
            pool.acquire(), timeout=self._connection_timeout)
        try:
            try:
                if _pg_in_transaction(conn):
                    logger.warning(
                        "🔌 vacuum(%s): conn في tx عالقة — "
                        "rollback وقائي قبل VACUUM", table)
                    await asyncio.wait_for(
                        conn.rollback(),
                        timeout=PG_ROLLBACK_ON_RETURN_TIMEOUT)
            except Exception as _tx_e:
                logger.debug("vacuum pre-tx check: %s", _tx_e)

            _original_timeout: Optional[str] = None
            try:
                _original_timeout = await conn.fetchval(
                    "SHOW statement_timeout")
            except Exception as _sv_e:
                logger.debug(
                    "SHOW statement_timeout: %s", _sv_e)
            _timeout_overridden = False
            try:
                await conn.execute(
                    "SET statement_timeout = 0")
                _timeout_overridden = True
            except Exception as _st_e:
                logger.debug(
                    "SET statement_timeout=0: %s", _st_e)
            try:
                await asyncio.wait_for(
                    conn.execute("VACUUM (ANALYZE) {}".format(_validate_col(table))),
                    timeout=vacuum_timeout)
                logger.debug("🧹 PG VACUUM (ANALYZE) {}".format(_validate_col(table)))
            finally:
                if _timeout_overridden and _original_timeout is not None:
                    try:
                        await conn.execute(
                            "SET statement_timeout = "
                            f"'{_original_timeout}'")
                    except Exception as _rst_e:
                        logger.debug(
                            "restore statement_timeout: %s",
                            _rst_e)
        finally:
            try:
                await pool.release(conn)
            except Exception as e:
                logger.warning(
                    f"⚠️ release after VACUUM {table}: {e}")

    async def _tune_heavy_tables_autovacuum(self, conn) -> int:
        if not USE_POSTGRES:
            return 0
        if self._autovacuum_tuned:
            return 0
        tuned = 0
        failed = 0
        try:
            all_tables = (list(HEAVY_TABLES_FOR_AUTOVACUUM)
                          + list(SMALL_TABLES_FOR_AUTOVACUUM))
            if not all_tables:
                return 0
            existing_rows = await conn.fetch(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = current_schema() "
                "  AND table_name = ANY($1::text[])",
                all_tables)
            existing_tables = {r["table_name"] for r in existing_rows}
            for table in HEAVY_TABLES_FOR_AUTOVACUUM:
                if table not in existing_tables:
                    continue
                try:
                    await conn.execute(
                        "ALTER TABLE {} SET ("
                        "autovacuum_vacuum_scale_factor = 0.02, "
                        "autovacuum_analyze_scale_factor = 0.01, "
                        "autovacuum_vacuum_cost_delay = 2, "
                        "autovacuum_vacuum_cost_limit = 2000"
                        f")".format(_validate_col(table)))
                    tuned += 1
                except Exception as te:
                    failed += 1
                    logger.debug(
                        f"⚠️ autovacuum tune heavy {table}: {te}")
            for table in SMALL_TABLES_FOR_AUTOVACUUM:
                if table not in existing_tables:
                    continue
                try:
                    await conn.execute(
                        "ALTER TABLE {} SET ("
                        "autovacuum_vacuum_scale_factor = 0.0, "
                        "autovacuum_vacuum_threshold = 5, "
                        "autovacuum_analyze_scale_factor = 0.0, "
                        "autovacuum_analyze_threshold = 5, "
                        "autovacuum_vacuum_cost_delay = 2, "
                        "autovacuum_vacuum_cost_limit = 2000"
                        f")".format(_validate_col(table)))
                    tuned += 1
                except Exception as te:
                    failed += 1
                    logger.debug(
                        f"⚠️ autovacuum tune small {table}: {te}")
            if tuned:
                logger.info(
                    f"✅ v7.7.54: ضُبِط autovacuum على {tuned} جدول "
                    f"({len(HEAVY_TABLES_FOR_AUTOVACUUM)} heavy + "
                    f"{len(SMALL_TABLES_FOR_AUTOVACUUM)} small) — "
                    f"{failed} فشل")
            if failed == 0:
                self._autovacuum_tuned = True
            else:
                logger.warning(
                    f"⚠️ v7.7.54: autovacuum — {failed} جدول فشل، "
                    f"ستُعاد المحاولة في الإقلاع التالي")
        except Exception as e:
            logger.warning(
                f"⚠️ _tune_heavy_tables_autovacuum: {e}")
        return tuned

    async def _analyze_after_tune(self, conn) -> int:
        if not USE_POSTGRES:
            return 0
        all_tables = (list(HEAVY_TABLES_FOR_AUTOVACUUM)
                      + list(SMALL_TABLES_FOR_AUTOVACUUM))
        seen = set()
        tables_unique: List[str] = []
        for t in all_tables:
            if t not in seen:
                seen.add(t)
                tables_unique.append(t)

        async def _do_analyze():
            try:
                async with self.connection() as c:
                    tables_csv = ", ".join(tables_unique)
                    try:
                        await c.execute(f"ANALYZE {tables_csv}")
                        logger.info(
                            "📊 v7.7.39: ANALYZE على "
                            f"{len(tables_unique)} جدول في أمر واحد")
                    except Exception as bulk_e:
                        logger.debug(
                            f"bulk ANALYZE فشل، fallback فردي: {bulk_e}")
                        for table in tables_unique:
                            try:
                                await c.execute("ANALYZE {}".format(_validate_col(table)))
                            except Exception as ae:
                                logger.debug(
                                    f"ANALYZE {table}: {ae}")
                        logger.info(
                            "📊 v7.7.39: ANALYZE فردي على "
                            f"{len(tables_unique)} جدول")
            except Exception as ae:
                logger.debug(f"_do_analyze: {ae}")

        self._spawn_bg_task(_do_analyze())
        return len(tables_unique)

    async def _ensure_materialized_views_postgres(self, conn) -> bool:
        if not USE_POSTGRES:
            self._mv_available = False
            return False
        try:
            exists = await conn.fetchval(
                "SELECT 1 FROM pg_matviews "
                "WHERE matviewname = 'mv_active_user_limits'")
            if not exists:
                if not await _table_exists(conn, "subscriptions"):
                    logger.info(
                        "⏩ mv: subscriptions غير موجود — تأجيل")
                    self._mv_available = False
                    return False
                if not await _table_exists(conn, "plans"):
                    logger.info("⏩ mv: plans غير موجود — تأجيل")
                    self._mv_available = False
                    return False
                try:
                    await conn.execute("""
                        CREATE MATERIALIZED VIEW mv_active_user_limits AS
                        SELECT s.user_id,
                               MAX(p.max_channels) AS max_channels,
                               MAX(p.max_posts) AS max_posts
                        FROM subscriptions s
                        JOIN plans p ON s.plan_id = p.id
                        WHERE s.status = 'active'
                          AND s.end_date > NOW()
                          AND p.is_active = 1
                        GROUP BY s.user_id
                    """)
                    logger.info("✅ mv_active_user_limits أُنشئ")
                except Exception as create_e:
                    err_lower = str(create_e).lower()
                    if ("already exists" in err_lower
                            or "duplicate" in err_lower):
                        logger.info(
                            "ℹ️ mv_active_user_limits أُنشئ من "
                            "instance آخر")
                    else:
                        logger.warning(
                            "⚠️ فشل إنشاء mv_active_user_limits: "
                            f"{create_e} — تعطيل MV، fallback "
                            f"للاستعلامات المباشرة")
                        self._mv_available = False
                        return False
            else:
                logger.info("⏩ mv_active_user_limits موجود")

            # Ensure older materialized views also receive the lookup index.
            # Previously this ran only during initial view creation.
            try:
                await conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS "
                    "idx_mv_active_user_limits_user_id "
                    "ON mv_active_user_limits(user_id)")
            except Exception as idx_e:
                logger.warning(f"⚠️ فهرس MV: {idx_e}")

            row_count = await conn.fetchval(
                "SELECT COUNT(*) FROM mv_active_user_limits")
            if not row_count:
                try:
                    await conn.execute(
                        "REFRESH MATERIALIZED VIEW "
                        "mv_active_user_limits")
                    logger.info("✅ mv_active_user_limits مُعبّأ")
                    self._mv_last_refresh_mono = time.monotonic()
                except Exception as rf_e:
                    logger.debug(f"⚠️ تعبئة MV: {rf_e}")
            self._mv_available = True
            return True
        except Exception as e:
            logger.warning(
                f"⚠️ _ensure_materialized_views_postgres: {e}")
            self._mv_available = False
            return False

    async def _maybe_refresh_mv(self) -> bool:
        if not USE_POSTGRES or not self._mv_available:
            return False
        now_mono = time.monotonic()
        if (now_mono - self._mv_last_refresh_mono
                < self._mv_refresh_cooldown):
            return False
        async with self._mv_refresh_lock:
            now_mono = time.monotonic()
            if (now_mono - self._mv_last_refresh_mono
                    < self._mv_refresh_cooldown):
                return False
            success = False
            try:
                async with self.connection() as conn:
                    try:
                        await conn.execute(
                            "REFRESH MATERIALIZED VIEW CONCURRENTLY "
                            "mv_active_user_limits")
                    except Exception:
                        await conn.execute(
                            "REFRESH MATERIALIZED VIEW "
                            "mv_active_user_limits")
                logger.debug("🔄 mv_active_user_limits محدّث")
                success = True
                return True
            except Exception as e:
                logger.warning(f"⚠️ MV refresh: {e}")
                return False
            finally:
                if success:
                    self._mv_last_refresh_mono = time.monotonic()
                else:
                    short_cooldown = max(
                        60.0, self._mv_refresh_cooldown * 0.1)
                    self._mv_last_refresh_mono = (
                        time.monotonic()
                        - (self._mv_refresh_cooldown - short_cooldown))

    async def _pg_check_tx_alive(self, conn) -> bool:
        if not USE_POSTGRES:
            return True
        try:
            await conn.fetchval("SELECT 1")
            return True
        except Exception as e:
            msg = str(e).lower()
            if ("current transaction is aborted" in msg
                    or "infailedsqltransaction" in msg):
                logger.debug(
                    f"_pg_check_tx_alive: tx aborted — {e}")
            else:
                logger.warning(
                    f"_pg_check_tx_alive: conn unusable "
                    f"(likely dead/network) — {e}")
            return False

    async def _run_with_savepoint(
        self, conn, sp_name: str, func,
        *args, on_fail: str = "log", **kwargs,
    ) -> Tuple[bool, Optional[Exception]]:
        if not USE_POSTGRES:
            try:
                await func(*args, **kwargs)
                return True, None
            except Exception as e:
                if on_fail == "raise":
                    raise
                logger.warning(f"⚠️ {sp_name}: {e}")
                return False, e

        sp_safe = re.sub(r"[^a-zA-Z0-9_]", "_", sp_name)

        try:
            await conn.execute(f"SAVEPOINT {sp_safe}")
        except Exception as sp_e:
            logger.error(
                f"❌ SAVEPOINT {sp_safe} فشل: {sp_e} "
                f"— tx الأم قد تكون مُجهَضة")
            return False, sp_e

        try:
            await func(*args, **kwargs)
        except Exception as e:
            logger.warning(f"⚠️ {sp_safe} رمت استثناء: {e}")
            await self._safe_rollback_savepoint(conn, sp_safe)
            if on_fail == "raise":
                raise
            return False, e

        try:
            await conn.execute(f"RELEASE SAVEPOINT {sp_safe}")
            return True, None
        except Exception as rel_e:
            logger.warning(
                f"⚠️ {sp_safe}: الدالة أرجعت بنجاح لكن tx مُجهَضة "
                f"— استرجاع عبر ROLLBACK TO SAVEPOINT: {rel_e}"
            )
            await self._safe_rollback_savepoint(conn, sp_safe)
            if on_fail == "raise":
                raise RuntimeError(
                    f"{sp_safe}: function returned but tx was aborted"
                ) from rel_e
            return False, rel_e

    async def _safe_rollback_savepoint(
        self, conn, sp_safe: str,
    ) -> None:
        if not USE_POSTGRES:
            return
        try:
            await conn.execute(f"ROLLBACK TO SAVEPOINT {sp_safe}")
            await conn.execute(f"RELEASE SAVEPOINT {sp_safe}")
            logger.debug(f"✅ استُعيدت tx من {sp_safe}")
        except Exception as rb_e:
            logger.error(
                f"❌ ROLLBACK TO SAVEPOINT {sp_safe} فشل: {rb_e} "
                f"— tx الأم قد لا تُستعاد")

    def _spawn_bg_task(self, coro) -> Optional[asyncio.Task]:
        if self._closing or self._closed:
            logger.debug(
                "⚠️ _spawn_bg_task: DB في حالة إغلاق — "
                "تجاهل إنشاء المهمة")
            try:
                coro.close()
            except Exception:
                pass
            return None
        try:
            task = asyncio.create_task(coro)
        except Exception as e:
            logger.warning(f"⚠️ فشل create_task: {e}")
            try:
                coro.close()
            except Exception:
                pass
            return None
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    def _track_sqlite_conn(self, conn) -> None:
        if conn is None:
            return
        try:
            self._active_sqlite_conns.add(conn)
            return
        except TypeError as e:
            if self._use_weakset:
                logger.warning(
                    f"⚠️ WeakSet غير مدعوم لـ SQLite conn: {e} "
                    "— التحويل إلى set() عادي")
                self._active_sqlite_conns = set()
                self._use_weakset = False
                try:
                    self._active_sqlite_conns.add(conn)
                    return
                except Exception as e2:
                    logger.debug(f"_track_sqlite_conn fallback: {e2}")
        except Exception as e:
            logger.debug(f"_track_sqlite_conn: {e}")

    def _untrack_sqlite_conn(self, conn) -> None:
        if conn is None:
            return
        try:
            self._active_sqlite_conns.discard(conn)
        except Exception:
            pass
        if self._use_alive_cache and self._sqlite_alive_ts is not None:
            try:
                self._sqlite_alive_ts.pop(conn, None)
            except (TypeError, KeyError):
                pass

    async def initialize(self):
        if self._initialized:
            return
        async with self._lifecycle_lock:
            if self._initialized:
                return
            if self._closing:
                raise RuntimeError("Database is closing")
            await self._do_initialize()
            self._closed = False

    async def _do_initialize(self):
        try:
            if USE_POSTGRES:
                self._pool = await _create_pool_with_retry(
                    self._pg_pool_factory, "PostgreSQL",
                    max_attempts=5, cleanup=self._pg_pool_cleanup)
                logger.info(
                    f"✅ Pool PostgreSQL جاهز "
                    f"(min={max(10, self._min_connections)}, "
                    f"max={self._max_connections}) "
                    f"[synchronous_commit=off, "
                    f"max_inactive_lifetime={PG_MAX_INACTIVE_LIFETIME:.0f}s, "
                    f"TCP-keepalive={PG_TCP_KEEPIDLE}s, "
                    f"rollback-on-return={PG_ROLLBACK_ON_RETURN_TIMEOUT:.1f}s, "
                    f"stmt_cache={PG_STATEMENT_CACHE_SIZE}, "
                    f"pooled_endpoint={'yes' if _PG_IS_POOLED else 'no'}]")
            elif USE_MYSQL:
                self._pool = await _create_pool_with_retry(
                    self._mysql_pool_factory, "MySQL",
                    max_attempts=5, cleanup=self._mysql_pool_cleanup)
                logger.info(
                    f"✅ Pool MySQL جاهز "
                    f"(min={self._min_connections}, "
                    f"max={self._max_connections})")
            else:
                conn = await _create_pool_with_retry(
                    self._sqlite_pool_factory, "SQLite",
                    max_attempts=3)
                self._sqlite_queue = asyncio.Queue(
                    maxsize=self._sqlite_pool_size)
                await self._sqlite_queue.put(conn)
                self._sqlite_open_count = 1
                logger.info(
                    f"✅ Pool SQLite جاهز "
                    f"(size={self._sqlite_pool_size}, initial=1)")
            self._pool_none_warned = False
            if self._cleanup_task is None or self._cleanup_task.done():
                self._cleanup_task = asyncio.create_task(
                    self._auto_cleanup_locks())
            if (USE_POSTGRES
                    and IDLE_TX_AUDIT_ENABLED
                    and (self._idle_tx_audit_task is None
                         or self._idle_tx_audit_task.done())):
                try:
                    self._idle_tx_audit_task = asyncio.create_task(
                        self._auto_audit_idle_tx(),
                        name="db_idle_tx_audit")
                except Exception as _ita_e:
                    logger.warning(
                        f"⚠️ v7.7.62: فشل بدء idle-tx audit: "
                        f"{_ita_e}")
                    self._idle_tx_audit_task = None
            self._initialized = True
        except Exception as e:
            if self._pool is not None:
                try:
                    if USE_POSTGRES:
                        await self._pool.close()
                    elif USE_MYSQL:
                        self._pool.close()
                        await self._pool.wait_closed()
                except Exception:
                    pass
                self._pool = None
            if self._sqlite_queue is not None:
                try:
                    while not self._sqlite_queue.empty():
                        conn = await self._sqlite_queue.get()
                        self._untrack_sqlite_conn(conn)
                        try:
                            await conn.close()
                        except Exception:
                            pass
                except Exception:
                    pass
                self._sqlite_queue = None
                self._sqlite_open_count = 0
            logger.error(f"❌ فشل التهيئة: {e}", exc_info=True)
            raise

    async def _create_sqlite_connection(self):
        conn = None
        try:
            conn = await aiosqlite.connect(
                str(PATHS.DB),
                timeout=self._connection_timeout,
                check_same_thread=False)
            conn.row_factory = aiosqlite.Row
            pragmas = [
                ("busy_timeout", "10000"),
                ("journal_mode", "WAL"),
                ("synchronous", "NORMAL"),
                ("foreign_keys", "ON"),
                ("cache_size", "-20000"),
                ("temp_store", "MEMORY"),
                ("wal_autocheckpoint", "1000"),
                ("mmap_size", "268435456"),
            ]
            for name, value in pragmas:
                try:
                    await conn.execute(f"PRAGMA {name}={value}")
                except Exception as pe:
                    logger.debug(f"⚠️ PRAGMA {name}={value}: {pe}")
            self._track_sqlite_conn(conn)
            return conn
        except Exception as e:
            logger.error(f"❌ فشل SQLite conn: {e}")
            if conn is not None:
                try:
                    await conn.close()
                except Exception:
                    pass
            return None

    async def _pg_init_connection(self, conn) -> None:
        try:
            transport = None
            try:
                transport = getattr(conn, "_transport", None)
                if transport is None:
                    protocol = getattr(conn, "_protocol", None)
                    if protocol is not None:
                        transport = getattr(
                            protocol, "_transport", None)
            except Exception as te:
                logger.debug(
                    f"_pg_init_connection transport lookup: {te}")
            if transport is None:
                logger.debug(
                    "_pg_init_connection: transport غير متاح "
                    "(إصدار asyncpg مختلف) — تخطي socket options")
                return
            sock = None
            try:
                sock = transport.get_extra_info("socket")
            except Exception as se:
                logger.debug(f"get_extra_info: {se}")
            if sock is None:
                return
            try:
                sock.setsockopt(
                    socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            except (OSError, AttributeError) as ke:
                logger.debug(f"SO_KEEPALIVE: {ke}")
                return
            if hasattr(socket, "TCP_KEEPIDLE"):
                try:
                    sock.setsockopt(
                        socket.IPPROTO_TCP,
                        socket.TCP_KEEPIDLE,
                        PG_TCP_KEEPIDLE)
                except OSError as e:
                    logger.debug(f"TCP_KEEPIDLE: {e}")
            if hasattr(socket, "TCP_KEEPINTVL"):
                try:
                    sock.setsockopt(
                        socket.IPPROTO_TCP,
                        socket.TCP_KEEPINTVL,
                        PG_TCP_KEEPINTVL)
                except OSError as e:
                    logger.debug(f"TCP_KEEPINTVL: {e}")
            if hasattr(socket, "TCP_KEEPCNT"):
                try:
                    sock.setsockopt(
                        socket.IPPROTO_TCP,
                        socket.TCP_KEEPCNT,
                        PG_TCP_KEEPCNT)
                except OSError as e:
                    logger.debug(f"TCP_KEEPCNT: {e}")

            self._tcp_keepalive_applied = True

            logger.debug(
                "🔌 PG conn: TCP keepalive مُفعَّل "
                f"(idle={PG_TCP_KEEPIDLE}s, "
                f"intvl={PG_TCP_KEEPINTVL}s, "
                f"cnt={PG_TCP_KEEPCNT})")
        except Exception as e:
            logger.debug(f"_pg_init_connection: {e}")

    async def _sqlite_is_alive(self, conn) -> bool:
        if not self._use_alive_cache or self._sqlite_alive_ts is None:
            cursor = None
            try:
                cursor = await conn.execute("SELECT 1")
                await cursor.fetchone()
                return True
            except Exception:
                return False
            finally:
                if cursor is not None:
                    try:
                        await cursor.close()
                    except Exception:
                        pass
        now = time.monotonic()
        try:
            last = self._sqlite_alive_ts.get(conn, 0)
        except (TypeError, KeyError):
            if not self._alive_cache_warned:
                logger.debug(
                    "⚠️ WeakKeyDictionary.get فشل — fallback مباشر")
                self._alive_cache_warned = True
            cursor = None
            try:
                cursor = await conn.execute("SELECT 1")
                await cursor.fetchone()
                return True
            except Exception:
                return False
            finally:
                if cursor is not None:
                    try:
                        await cursor.close()
                    except Exception:
                        pass
        if now - last < self._sqlite_alive_check_interval:
            return True
        cursor = None
        try:
            cursor = await conn.execute("SELECT 1")
            await cursor.fetchone()
            try:
                self._sqlite_alive_ts[conn] = now
            except (TypeError, KeyError):
                pass
            return True
        except Exception:
            try:
                self._sqlite_alive_ts.pop(conn, None)
            except (TypeError, KeyError):
                pass
            return False
        finally:
            if cursor is not None:
                try:
                    await cursor.close()
                except Exception:
                    pass

    async def close(self, raise_on_error: bool = False):
        async with self._lifecycle_lock:
            if self._closed:
                return
            self._closing = True
            cleanup_error: Optional[BaseException] = None
            try:
                tasks = []
                if self._cleanup_task:
                    self._cleanup_task.cancel()
                    tasks.append(self._cleanup_task)
                if self._secondary_index_task:
                    self._secondary_index_task.cancel()
                    tasks.append(self._secondary_index_task)
                if getattr(self, "_cache_cleanup_task", None):
                    self._cache_cleanup_task.cancel()
                    tasks.append(self._cache_cleanup_task)
                if getattr(self, "_idle_tx_audit_task", None):
                    self._idle_tx_audit_task.cancel()
                    tasks.append(self._idle_tx_audit_task)
                for bg in list(self._bg_tasks):
                    if not bg.done():
                        bg.cancel()
                        tasks.append(bg)
                if tasks:
                    results = await asyncio.gather(
                        *tasks, return_exceptions=True)
                    for r in results:
                        if isinstance(r, Exception) and not isinstance(
                                r, asyncio.CancelledError):
                            logger.warning(
                                f"⚠️ فشل task أثناء close: {r}")
                self._bg_tasks.clear()
                if USE_POSTGRES and self._pool:
                    try:
                        await self._pool.close()
                    except Exception as e:
                        logger.warning(f"⚠️ إغلاق PG pool: {e}")
                        cleanup_error = cleanup_error or e
                    finally:
                        self._pool = None
                elif USE_MYSQL and self._pool:
                    try:
                        self._pool.close()
                        await self._pool.wait_closed()
                    except Exception as e:
                        logger.warning(f"⚠️ إغلاق MySQL pool: {e}")
                        cleanup_error = cleanup_error or e
                    finally:
                        self._pool = None
                else:
                    if self._sqlite_queue is not None:
                        try:
                            while not self._sqlite_queue.empty():
                                conn = await self._sqlite_queue.get()
                                self._untrack_sqlite_conn(conn)
                                try:
                                    await conn.close()
                                except Exception as e:
                                    cleanup_error = cleanup_error or e
                        except Exception as e:
                            logger.warning(
                                f"⚠️ إغلاق SQLite queue: {e}")
                            cleanup_error = cleanup_error or e
                        finally:
                            self._sqlite_queue = None
                            self._sqlite_open_count = 0
                    if self._active_sqlite_conns:
                        active_count = len(self._active_sqlite_conns)
                        logger.info(
                            f"⏳ انتظار {active_count} SQLite conn نشط "
                            f"(grace period 5s)...")
                        grace_deadline = time.monotonic() + 5.0
                        while (self._active_sqlite_conns
                               and time.monotonic() < grace_deadline):
                            await asyncio.sleep(0.1)
                        remaining = list(self._active_sqlite_conns)
                        if remaining:
                            logger.warning(
                                f"⚠️ إغلاق قسري لـ {len(remaining)} "
                                f"SQLite conn بعد انتهاء grace")
                        for conn in remaining:
                            try:
                                await conn.close()
                            except Exception as e:
                                cleanup_error = cleanup_error or e
                    try:
                        self._active_sqlite_conns.clear()
                    except Exception:
                        pass
                    if (self._use_alive_cache
                            and self._sqlite_alive_ts is not None):
                        try:
                            self._sqlite_alive_ts.clear()
                        except Exception:
                            pass
                try:
                    await clear_all_caches()
                except Exception:
                    pass
                self._cleanup_task = None
                self._secondary_index_task = None
                self._cache_cleanup_task = None
                self._idle_tx_audit_task = None
                self._closed = True
            except BaseException as be:
                cleanup_error = be
            finally:
                self._initialized = False
                self._closing = False
            if cleanup_error is not None:
                if raise_on_error:
                    raise cleanup_error
                logger.warning(
                    "⚠️ DB close completed with cleanup errors: %s",
                    type(cleanup_error).__name__)

    async def reconnect(self):
        try:
            logger.info("🔄 إعادة الاتصال...")
            try:
                await self.close()
            except Exception as e:
                logger.warning(f"⚠️ close في reconnect: {e}")
            self._closed = False
            self._closing = False
            await self.initialize()
            try:
                async with self.connection() as conn:
                    await self._create_tables(conn=conn)
                    await self._migrate_schema(conn)
            except Exception as e:
                logger.warning(f"⚠️ re-migrate: {e}")
            if CACHE_AVAILABLE and (
                self._cache_cleanup_task is None
                or self._cache_cleanup_task.done()
            ):
                self._cache_cleanup_task = asyncio.create_task(
                    cache_cleanup_task())
            logger.info("✅ reconnect نجح")
            return True
        except Exception as e:
            logger.error(f"❌ reconnect: {e}", exc_info=True)
            return False

    async def _recover_pool(self):
        if self._recovering_pool:
            return
        async with self._recover_lock:
            if self._recovering_pool:
                return
            self._recovering_pool = True
        try:
            pool_healthy = False
            if self._pool is not None:
                try:
                    test_conn = await asyncio.wait_for(
                        self._pool.acquire(), timeout=3.0)
                    try:
                        await asyncio.wait_for(
                            test_conn.fetchval("SELECT 1"), timeout=2.0)
                        pool_healthy = True
                    finally:
                        try:
                            await self._pool.release(test_conn)
                        except Exception:
                            pass
                except Exception as _te:
                    logger.debug(
                        f"_recover_pool: pool test failed: {_te}")
                    pool_healthy = False

            if pool_healthy:
                logger.info(
                    "✅ _recover_pool: pool سليم — لا حاجة لإعادة إنشاء")
                return

            logger.warning(
                "🔄 _recover_pool: pool غير صحي — إعادة إنشاء...")
            await asyncio.sleep(2)
            await self.reconnect()
        except Exception as e:
            logger.error(f"❌ فشل _recover_pool: {e}")
        finally:
            self._recovering_pool = False

    async def _acquire_pool_connection(self):
        """Acquire a pooled connection with bounded retries for PG timeouts.

        Retrying is safe here because no SQL or transaction work has started.
        Keep MySQL behavior unchanged; PostgreSQL gets two short retries to
        absorb brief pool contention without triggering pool reconstruction.
        """
        started = time.monotonic()
        attempts = 3 if USE_POSTGRES else 1
        try:
            for attempt in range(attempts):
                try:
                    return await asyncio.wait_for(
                        self._pool.acquire(),
                        timeout=self._connection_timeout)
                except asyncio.TimeoutError as e:
                    if attempt >= attempts - 1:
                        raise RuntimeError(
                            "DB pool acquire timeout") from e
                    delay = 0.25 * (attempt + 1)
                    logger.warning(
                        "⚠️ PostgreSQL pool acquire timed out "
                        "(attempt %d/%d); retrying in %.2fs",
                        attempt + 1, attempts, delay)
                    await asyncio.sleep(delay)
        finally:
            self._log_db_phase("pool_acquire", started)

    def _log_db_phase(self, phase: str, started: float) -> None:
        """Log slow DB lifecycle phases without query text or parameters."""
        try:
            elapsed = time.monotonic() - started
            if elapsed > self._slow_query_log_threshold:
                logger.warning(
                    "🐌 DB phase %s (%.3fs)", phase, elapsed)
        except Exception:
            # Diagnostics must never affect database behavior.
            pass

    async def _replace_pg_connection(self, conn, reason: str):
        """Destroy a stale/poisoned PostgreSQL connection and acquire a replacement.

        The old connection is never returned to the caller, even if destroying,
        releasing, or acquiring its replacement fails.
        """
        started = time.monotonic()
        logger.warning("🔌 Recycling PostgreSQL connection: %s", reason)
        try:
            try:
                await self._destroy_connection(conn)
            except Exception as destroy_error:
                logger.warning(
                    "PostgreSQL stale connection destroy failed: %s",
                    destroy_error)
        finally:
            try:
                await self._pool.release(conn)
            except Exception as release_error:
                # asyncpg may reject release after terminate(); the connection
                # is already unusable and must not be handed back to callers.
                logger.debug(
                    "PostgreSQL stale connection release: %s",
                    release_error)
        try:
            return await self._acquire_pool_connection()
        finally:
            self._log_db_phase("pg_connection_recycle", started)

    async def _get_connection(self):
        if self._closing:
            raise RuntimeError("Database is closing")
        if not self._initialized:
            await self.initialize()
        if USE_POSTGRES or USE_MYSQL:
            if self._pool is None:
                raise RuntimeError("DB pool is None")
            try:
                conn = await self._acquire_pool_connection()
                if USE_MYSQL:
                    try:
                        await self._execute_with_conn(
                            conn, "SET SESSION FOREIGN_KEY_CHECKS=1"
                        )
                    except Exception:
                        pass
                elif USE_POSTGRES:
                    try:
                        now = time.monotonic()
                        last_used = self._conn_last_used.get(conn, 0.0)
                        if now - last_used > PG_CONN_PING_IDLE_THRESHOLD:
                            poisoned = False
                            try:
                                poisoned = _pg_in_transaction(conn)
                            except Exception as tx_e:
                                logger.debug(
                                    f"is_in_transaction check: {tx_e}")
                            if poisoned:
                                logger.warning(
                                    f"🔌 PG conn مُلوّث بـ "
                                    f"idle-in-transaction "
                                    f"(idle={now - last_used:.1f}s) "
                                    f"— destroy+re-acquire")
                                stale_conn = conn
                                conn = None
                                conn = await self._replace_pg_connection(
                                    stale_conn, "connection is in transaction")
                            else:
                                try:
                                    await asyncio.wait_for(
                                        conn.fetchval("SELECT 1"),
                                        timeout=PG_CONN_PING_TIMEOUT)
                                except (asyncio.TimeoutError,
                                        Exception) as _pe:
                                    logger.debug(
                                        f"🔌 stale PG conn detected "
                                        f"(idle={now - last_used:.1f}s) "
                                        f"— recycling: {_pe}")
                                    stale_conn = conn
                                    conn = None
                                    conn = await self._replace_pg_connection(
                                        stale_conn, "idle connection ping failed")
                        try:
                            self._conn_last_used[conn] = now
                        except (TypeError, KeyError) as _ck_e:
                            if not self._use_weak_conn_cache:
                                logger.debug(
                                    f"_conn_last_used set: {_ck_e}")
                    except Exception as _pbe:
                        if conn is None:
                            raise RuntimeError(
                                "PostgreSQL connection recycle failed; "
                                "no usable connection is available") from _pbe
                        logger.debug(
                            f"ping-before-use error (non-fatal): "
                            f"{_pbe}")
                return conn
            except asyncio.TimeoutError:
                raise RuntimeError("DB pool acquire timeout")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                err = str(e).lower()
                if "pool" in err or "closed" in err or "acquire" in err:
                    raise RuntimeError(
                        f"DB pool unavailable: {e}") from e
                raise
        else:
            try:
                conn = await asyncio.wait_for(
                    self._sqlite_queue.get(), timeout=1.0)
                if not await self._sqlite_is_alive(conn):
                    logger.warning("⚠️ SQLite conn ميت — استبدال")
                    self._untrack_sqlite_conn(conn)
                    try:
                        await conn.close()
                    except Exception:
                        pass
                    async with self._sqlite_count_lock:
                        self._sqlite_open_count = max(
                            0, self._sqlite_open_count - 1)
                    reserved = False
                    async with self._sqlite_creation_lock:
                        async with self._sqlite_count_lock:
                            if self._sqlite_open_count < self._sqlite_pool_size:
                                self._sqlite_open_count += 1
                                reserved = True
                    if reserved:
                        new_conn = await self._create_sqlite_connection()
                        if new_conn is not None:
                            return new_conn
                        async with self._sqlite_count_lock:
                            self._sqlite_open_count = max(
                                0, self._sqlite_open_count - 1)
                    raise RuntimeError("فشل استبدال SQLite conn")
                return conn
            except asyncio.TimeoutError:
                reserved = False
                async with self._sqlite_creation_lock:
                    async with self._sqlite_count_lock:
                        if self._sqlite_open_count < self._sqlite_pool_size:
                            self._sqlite_open_count += 1
                            reserved = True
                if reserved:
                    conn = await self._create_sqlite_connection()
                    if conn is not None:
                        return conn
                    async with self._sqlite_count_lock:
                        self._sqlite_open_count = max(
                            0, self._sqlite_open_count - 1)
                return await asyncio.wait_for(
                    self._sqlite_queue.get(),
                    timeout=self._connection_timeout)

    async def _return_connection(self, conn):
        try:
            if USE_POSTGRES:
                try:
                    self._conn_last_used[conn] = time.monotonic()
                except (TypeError, KeyError):
                    pass
        except Exception:
            pass
        if USE_POSTGRES or USE_MYSQL:
            if self._pool is None:
                if not self._pool_none_warned:
                    logger.warning(
                        "⚠️ pool=None أثناء release (إغلاق جارٍ) — "
                        "سيتم تجاهل هذه الرسالة لاحقاً")
                    self._pool_none_warned = True
                return
            must_destroy = False
            if USE_POSTGRES:
                try:
                    if _pg_in_transaction(conn):
                        logger.warning(
                            "⚠️ v7.7.61/63: PG conn في tx عند الإرجاع "
                            "— rollback وقائي (استخدم transaction() "
                            "للكتابة إن كنت تعتمد على commit تلقائي)")
                        try:
                            await asyncio.wait_for(
                                conn.rollback(),
                                timeout=PG_ROLLBACK_ON_RETURN_TIMEOUT)
                        except Exception as rbe:
                            logger.error(
                                f"❌ rollback وقائي فشل: {rbe} "
                                f"— الاتصال سيُدمَّر")
                            must_destroy = True
                except Exception as ce:
                    logger.debug(f"tx check on return: {ce}")
            if must_destroy:
                try:
                    await self._destroy_connection(conn)
                except Exception as de:
                    logger.debug(
                        f"_destroy_connection (post-rollback fail): {de}")
                try:
                    await self._pool.release(conn)
                except Exception as re_e:
                    logger.debug(
                        f"pool.release (destroyed conn): {re_e}")
                return
            try:
                await self._pool.release(conn)
            except Exception as e:
                logger.warning(f"⚠️ release فشل: {e} — destroy")
                try:
                    await self._destroy_connection(conn)
                except Exception as de:
                    logger.debug(
                        f"_destroy_connection بعد release failure: {de}")
        else:
            try:
                if self._sqlite_queue is not None:
                    try:
                        await asyncio.wait_for(
                            self._sqlite_queue.put(conn), timeout=1.0)
                    except asyncio.TimeoutError:
                        logger.warning("⚠️ طابور SQLite ممتلئ")
                        self._untrack_sqlite_conn(conn)
                        await conn.close()
                        async with self._sqlite_count_lock:
                            self._sqlite_open_count = max(
                                0, self._sqlite_open_count - 1)
                else:
                    self._untrack_sqlite_conn(conn)
                    await conn.close()
                    async with self._sqlite_count_lock:
                        self._sqlite_open_count = max(
                            0, self._sqlite_open_count - 1)
            except Exception as e:
                logger.warning(f"⚠️ إرجاع SQLite: {e}")
                self._untrack_sqlite_conn(conn)
                try:
                    await conn.close()
                except Exception:
                    pass
                async with self._sqlite_count_lock:
                    self._sqlite_open_count = max(
                        0, self._sqlite_open_count - 1)

    async def _destroy_connection(self, conn):
        if USE_POSTGRES:
            terminate = getattr(conn, "terminate", None)
            if callable(terminate):
                try:
                    terminate()
                except Exception as e:
                    logger.debug(f"PG terminate: {e}")
            else:
                close_fn = getattr(conn, "close", None)
                if callable(close_fn):
                    try:
                        result = close_fn()
                        if inspect.isawaitable(result):
                            await result
                    except Exception as e:
                        logger.debug(f"PG close: {e}")
            try:
                self._conn_last_used.pop(conn, None)
            except (TypeError, KeyError):
                pass
        elif USE_MYSQL:
            destroyed = False
            force_close = getattr(conn, "force_close", None)
            if callable(force_close):
                try:
                    result = force_close()
                    if inspect.isawaitable(result):
                        await result
                    destroyed = True
                except Exception as fc_e:
                    logger.debug(f"force_close: {fc_e}")
            if not destroyed:
                writer = getattr(conn, "_writer", None)
                if writer is not None and hasattr(writer, "close"):
                    try:
                        writer.close()
                        destroyed = True
                    except Exception as we:
                        logger.debug(f"writer.close: {we}")
            if not destroyed:
                try:
                    close_result = conn.close()
                    if inspect.isawaitable(close_result):
                        await close_result
                    destroyed = True
                except Exception as ce:
                    logger.debug(f"conn.close fallback: {ce}")
            if not destroyed:
                logger.warning(
                    "⚠️ MySQL: conn لم يُدمَّر — لن يُعاد للـ pool "
                    "(best-effort destroy)")
        else:
            self._untrack_sqlite_conn(conn)
            try:
                await conn.close()
            except Exception:
                pass
            async with self._sqlite_count_lock:
                self._sqlite_open_count = max(
                    0, self._sqlite_open_count - 1)

    @asynccontextmanager
    async def connection(self):
        conn = await self._get_connection()
        destroy = False
        try:
            yield conn
            if DB_TYPE == "sqlite":
                try:
                    if conn.in_transaction:
                        await conn.commit()
                except Exception as e:
                    destroy = True
                    logger.error(f"❌ SQLite COMMIT فشل: {e}")
                    raise
            elif USE_MYSQL:
                try:
                    await conn.commit()
                except Exception as e:
                    destroy = True
                    logger.warning(f"⚠️ MySQL commit: {e}")
                    raise
        except BaseException:
            if DB_TYPE == "sqlite":
                try:
                    if conn.in_transaction:
                        await conn.rollback()
                except Exception:
                    destroy = True
            elif USE_MYSQL:
                try:
                    await conn.rollback()
                except Exception:
                    destroy = True
            elif USE_POSTGRES:
                try:
                    if _pg_in_transaction(conn):
                        await asyncio.wait_for(
                            conn.rollback(),
                            timeout=PG_ROLLBACK_ON_RETURN_TIMEOUT)
                except Exception as rbe:
                    logger.warning(
                        f"⚠️ PG rollback in connection(): {rbe} "
                        f"— destroy")
                    destroy = True
            raise
        finally:
            if destroy:
                try:
                    await self._destroy_connection(conn)
                except Exception as de:
                    logger.warning(
                        f"⚠️ destroy in connection(): {de} — "
                        f"الاتصال سيُتجاهل (لا يُعاد للـ pool)")
            else:
                await self._return_connection(conn)

    _connection = connection

    @asynccontextmanager
    async def transaction(self):
        transaction_started = time.monotonic()
        acquire_started = time.monotonic()
        try:
            conn = await self._get_connection()
        finally:
            self._log_db_phase(
                "transaction_pool_acquire", acquire_started)

        tx = None
        destroy = False
        body_started = None
        body_logged = False
        begin_started = time.monotonic()
        try:
            try:
                if USE_POSTGRES:
                    tx = conn.transaction()
                    await tx.start()
                elif USE_MYSQL:
                    await self._execute_with_conn(
                        conn, "START TRANSACTION"
                    )
                else:
                    await conn.execute("BEGIN TRANSACTION")
            finally:
                self._log_db_phase(
                    "transaction_begin", begin_started)

            body_started = time.monotonic()
            yield conn
            self._log_db_phase("transaction_body", body_started)
            body_logged = True
            commit_started = time.monotonic()
            try:
                if USE_POSTGRES:
                    await asyncio.wait_for(
                        tx.commit(), timeout=self._commit_timeout)
                    try:
                        if _pg_in_transaction(conn):
                            logger.warning(
                                "⚠️ v7.7.61: PG tx داخلية مفتوحة "
                                "بعد commit — rollback وقائي")
                            await asyncio.wait_for(
                                conn.rollback(),
                                timeout=PG_ROLLBACK_ON_RETURN_TIMEOUT)
                    except Exception as inner_tx_e:
                        logger.error(
                            f"❌ rollback tx داخلية فشل: "
                            f"{inner_tx_e} — destroy")
                        destroy = True
                elif USE_MYSQL:
                    await asyncio.wait_for(
                        self._execute_with_conn(conn, "COMMIT"),
                        timeout=self._commit_timeout)
                else:
                    await asyncio.wait_for(
                        conn.execute("COMMIT"),
                        timeout=self._commit_timeout)
            except BaseException:
                destroy = True
                self._log_db_phase("transaction_commit", commit_started)
                raise
            else:
                self._log_db_phase("transaction_commit", commit_started)
        except BaseException as e:
            if body_started is not None and not body_logged:
                self._log_db_phase("transaction_body", body_started)
                body_logged = True
            rollback_started = time.monotonic()
            try:
                if USE_POSTGRES and tx is not None:
                    await asyncio.wait_for(
                        tx.rollback(), timeout=self._commit_timeout)
                elif USE_MYSQL:
                    await asyncio.wait_for(
                        self._execute_with_conn(conn, "ROLLBACK"),
                        timeout=self._commit_timeout)
                else:
                    await asyncio.wait_for(
                        conn.execute("ROLLBACK"),
                        timeout=self._commit_timeout)
            except BaseException as re_exc:
                if not isinstance(re_exc, asyncio.CancelledError):
                    logger.warning(f"⚠️ rollback: {re_exc}")
                destroy = True
            finally:
                self._log_db_phase(
                    "transaction_rollback", rollback_started)
            if not isinstance(e, asyncio.CancelledError):
                logger.error(f"❌ فشلت المعاملة: {e}", exc_info=True)
            raise
        finally:
            return_started = time.monotonic()
            try:
                if destroy:
                    try:
                        await self._destroy_connection(conn)
                    except asyncio.CancelledError:
                        try:
                            if USE_POSTGRES and hasattr(conn, "terminate"):
                                conn.terminate()
                            elif USE_MYSQL:
                                writer = getattr(conn, "_writer", None)
                                if writer is not None:
                                    writer.close()
                        except Exception:
                            pass
                        raise
                    except Exception as de:
                        logger.warning(
                            f"⚠️ destroy_connection: {de} — "
                            f"الاتصال سيُتجاهل")
                else:
                    await self._return_connection(conn)
            finally:
                self._log_db_phase(
                    "transaction_connection_return", return_started)
                self._log_db_phase(
                    "transaction_total", transaction_started)

    def _redact_slow_query(self, query: str, max_len: int = 500) -> str:
        safe = query[:max_len]
        safe = re.sub(r"\b\d{5,}\b", "[REDACTED]", safe)
        safe = re.sub(r"'[^']{20,}'", "'[LONG_STR]'", safe)
        safe = re.sub(
            r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b",
            "[EMAIL]", safe)
        return safe

    async def _execute_with_logging(
        self, query: str, params: tuple, conn, executor,
        skip_explain: bool = False,
    ):
        start = time.monotonic()
        try:
            result = await executor(query, params)
            elapsed = time.monotonic() - start
            if elapsed > self._slow_query_log_threshold:
                safe_query = self._redact_slow_query(query)
                logger.warning(
                    f"🐌 بطيء ({elapsed:.2f}s): {safe_query}")
                try:
                    caller_info = self._get_caller_info(skip_frames=0)
                    entry = {
                        'time': time.time(),
                        'elapsed': round(elapsed, 3),
                        'query': safe_query.replace('\n', ' ').strip(),
                        'caller_file': caller_info.get('file', '?'),
                        'caller_line': caller_info.get('line', 0),
                        'caller_func': caller_info.get('func', '?'),
                        'stack': caller_info.get('stack', []),
                        'params_count': len(params) if params else 0,
                        'conn_type': (
                            'pg' if USE_POSTGRES
                            else ('mysql' if USE_MYSQL else 'sqlite')),
                    }
                    async with self._slow_queries_lock:
                        self._slow_queries_log.append(entry)
                except Exception as e:
                    logger.debug(f"slow log entry failed: {e}")
                if self._explain_slow_queries and not skip_explain:
                    await self._log_explain(query, params, conn)
            return result
        except Exception as e:
            elapsed = time.monotonic() - start
            safe_query = self._redact_slow_query(query)
            logger.error(
                f"❌ فشل ({elapsed:.2f}s): {safe_query} | {e}")
            raise

    async def _log_explain(self, query: str, params: tuple, conn):
        try:
            upper_q = query.lstrip().upper()
            if not upper_q.startswith("SELECT"):
                return
            if " FOR UPDATE" in upper_q or " FOR SHARE" in upper_q:
                return
            if USE_POSTGRES:
                explain = await conn.fetch(
                    f"EXPLAIN (BUFFERS) {query}", *params)
                logger.info(
                    "📊 EXPLAIN:\n"
                    + "\n".join(str(r) for r in explain))
            elif USE_MYSQL:
                cursor = await conn.cursor()
                try:
                    await cursor.execute(f"EXPLAIN {query}", params)
                    explain = await cursor.fetchall()
                    logger.info(
                        "📊 EXPLAIN:\n"
                        + "\n".join(str(r) for r in explain))
                finally:
                    try:
                        await cursor.close()
                    except Exception:
                        pass
            else:
                cursor = await conn.execute(
                    f"EXPLAIN QUERY PLAN {query}", params)
                try:
                    explain = await cursor.fetchall()
                    logger.info(
                        "📊 EXPLAIN:\n"
                        + "\n".join(str(r) for r in explain))
                finally:
                    try:
                        await cursor.close()
                    except Exception:
                        pass
        except Exception as e:
            logger.warning(f"⚠️ EXPLAIN: {e}")

    async def _execute_with_retry(
        self, query: str, params, executor, max_retries=3,
    ):
        AsyncMySQLError = _ASYNC_MYSQL_ERROR
        last_exception = None
        for attempt in range(max_retries):
            try:
                return await executor(query, params)
            except Exception as e:
                last_exception = e
                retryable = False
                if DB_TYPE == "sqlite" and isinstance(e, sqlite3.Error):
                    if not isinstance(e, sqlite3.IntegrityError):
                        error_msg = str(e).lower()
                        if "malformed" in error_msg:
                            logger.error(
                                "❌ SQLite malformed — لا إعادة")
                            raise
                        if any(kw in error_msg for kw in [
                            "database is locked", "busy",
                            "disk i/o error",
                        ]):
                            retryable = True
                elif USE_POSTGRES and isinstance(
                        e, asyncpg.exceptions.DeadlockDetectedError):
                    retryable = True
                elif USE_POSTGRES and isinstance(
                        e, asyncpg.exceptions.PostgresConnectionError):
                    retryable = True
                    self._spawn_bg_task(self._recover_pool())
                elif (USE_POSTGRES and isinstance(e, RuntimeError)
                      and "pool unavailable" in str(e).lower()):
                    retryable = True
                    self._spawn_bg_task(self._recover_pool())
                elif USE_MYSQL and AsyncMySQLError is not None:
                    try:
                        if isinstance(e, AsyncMySQLError):
                            error_msg = str(e).lower()
                            if any(kw in error_msg for kw in [
                                "deadlock", "lock wait",
                                "connection", "timeout",
                            ]):
                                retryable = True
                            if "connection" in error_msg:
                                self._spawn_bg_task(self._recover_pool())
                    except Exception:
                        pass
                if retryable and attempt < max_retries - 1:
                    delay = (0.5 * (attempt + 1)) + (0.1 * attempt)
                    if self._recovering_pool:
                        delay = max(delay, 2.5)
                    logger.warning(
                        f"⚠️ إعادة {attempt + 1}/{max_retries} "
                        f"بعد {delay:.2f}s: {e}")
                    await asyncio.sleep(delay)
                    continue
                raise
        if last_exception is None:
            raise RuntimeError("max_retries=0")
        raise last_exception

    async def _execute_with_conn(self, conn, query: str, *params) -> int:
        q = _convert_placeholders(query)
        upper_q = q.upper().lstrip()
        is_ignore = upper_q.startswith("INSERT OR IGNORE")
        is_replace = upper_q.startswith("INSERT OR REPLACE")
        if is_ignore:
            q = await _convert_insert_or_ignore(q, conn)
        elif is_replace:
            q = await _convert_insert_or_replace(q, conn)
        if not is_ignore and not is_replace:
            q = _convert_upsert(q)
        params = _adapt_params(params, q) if params else ()
        if USE_POSTGRES:
            result = await self._execute_with_logging(
                q, params, conn,
                lambda q2, p2: conn.execute(q2, *p2))
            if not result:
                return 0
            parts = result.rsplit(None, 1)
            if len(parts) == 2:
                try:
                    return int(parts[-1])
                except (ValueError, TypeError):
                    pass
            return 0
        elif USE_MYSQL:
            cursor = await conn.cursor()
            try:
                await self._execute_with_logging(
                    q, params, conn,
                    lambda q2, p2: cursor.execute(q2, p2))
                return cursor.rowcount
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
        else:
            cursor = await self._execute_with_logging(
                q, params, conn,
                lambda q2, p2: conn.execute(q2, p2))
            try:
                return cursor.rowcount
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass

    async def _executemany_with_conn(
        self, conn, query: str, params_list: List[tuple],
    ) -> int:
        if not params_list:
            return 0
        q = _convert_placeholders(query)
        upper_q = q.upper().lstrip()
        is_ignore = upper_q.startswith("INSERT OR IGNORE")
        is_replace = upper_q.startswith("INSERT OR REPLACE")
        if is_ignore:
            q = await _convert_insert_or_ignore(q, conn)
        elif is_replace:
            q = await _convert_insert_or_replace(q, conn)
        if not is_ignore and not is_replace:
            q = _convert_upsert(q)
        params_list = [_adapt_params(p, q) for p in params_list]
        upper_q_after = q.upper().lstrip()
        is_idempotent = (
            " ON CONFLICT " in upper_q_after
            or upper_q_after.startswith("INSERT IGNORE "))
        if USE_POSTGRES:
            try:
                await conn.executemany(q, params_list)
                return len(params_list)
            except Exception as e:
                if not is_idempotent:
                    raise
                in_tx = _pg_in_transaction(conn)
                if in_tx:
                    logger.error(
                        f"❌ PG executemany فشل داخل transaction — "
                        f"لا يمكن fallback (tx ملغاة). "
                        f"نرفع الخطأ بدل ابتلاعه: {e}")
                    raise
                logger.warning(
                    f"⚠️ executemany فشل (autocommit) — "
                    f"fallback فردي: {e}")
                total = 0
                rowcount_re = re.compile(
                    r"\b(INSERT|UPDATE|DELETE)\s+\d+\s+(\d+)\s*$",
                    re.IGNORECASE)
                for params in params_list:
                    try:
                        result = await self._execute_with_logging(
                            q, params, conn,
                            lambda q2, p2: conn.execute(q2, *p2),
                            skip_explain=True)
                        m = rowcount_re.search(result or "")
                        total += int(m.group(2)) if m else 1
                    except Exception as fe:
                        logger.debug(
                            f"PG fallback فردي فشل: {fe}")
                        continue
                return total
        elif USE_MYSQL:
            cursor = await conn.cursor()
            try:
                await self._execute_with_logging(
                    q, params_list, conn,
                    lambda q2, p2: cursor.executemany(q2, p2),
                    skip_explain=True)
                return cursor.rowcount
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
        else:
            cursor = await self._execute_with_logging(
                q, params_list, conn,
                lambda q2, p2: conn.executemany(q2, p2),
                skip_explain=True)
            try:
                return cursor.rowcount
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass

    async def _fetchone_with_conn(self, conn, query: str, *params):
        q = _convert_placeholders(query)
        params = _adapt_params(params, q) if params else ()
        if USE_POSTGRES:
            row = await self._execute_with_logging(
                q, params, conn,
                lambda q2, p2: conn.fetchrow(q2, *p2))
            return dict(row) if row else None
        elif USE_MYSQL:
            cursor = await conn.cursor()
            try:
                await self._execute_with_logging(
                    q, params, conn,
                    lambda q2, p2: cursor.execute(q2, p2))
                row = await cursor.fetchone()
                desc = cursor.description
                if row and desc:
                    return dict(zip([d[0] for d in desc], row))
                return None
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
        else:
            cursor = await self._execute_with_logging(
                q, params, conn,
                lambda q2, p2: conn.execute(q2, p2))
            try:
                row = await cursor.fetchone()
                return dict(row) if row else None
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass

    async def _fetchall_with_conn(self, conn, query: str, *params):
        q = _convert_placeholders(query)
        params = _adapt_params(params, q) if params else ()
        if USE_POSTGRES:
            rows = await self._execute_with_logging(
                q, params, conn,
                lambda q2, p2: conn.fetch(q2, *p2))
            return [dict(row) for row in rows]
        elif USE_MYSQL:
            cursor = await conn.cursor()
            try:
                await self._execute_with_logging(
                    q, params, conn,
                    lambda q2, p2: cursor.execute(q2, p2))
                rows = await cursor.fetchall()
                desc = cursor.description
                if rows and desc:
                    cols = [d[0] for d in desc]
                    return [dict(zip(cols, row)) for row in rows]
                return []
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
        else:
            cursor = await self._execute_with_logging(
                q, params, conn,
                lambda q2, p2: conn.execute(q2, p2))
            try:
                rows = await cursor.fetchall()
                return [dict(row) for row in rows]
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass

    async def _fetchval_with_conn(
        self, conn, query: str, *params, default=None,
    ):
        q = _convert_placeholders(query)
        params = _adapt_params(params, q) if params else ()
        if USE_POSTGRES:
            val = await self._execute_with_logging(
                q, params, conn,
                lambda q2, p2: conn.fetchval(q2, *p2))
            return val if val is not None else default
        elif USE_MYSQL:
            cursor = await conn.cursor()
            try:
                await self._execute_with_logging(
                    q, params, conn,
                    lambda q2, p2: cursor.execute(q2, p2))
                row = await cursor.fetchone()
                if not row:
                    return default
                val = row[0]
                return val if val is not None else default
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
        else:
            cursor = await self._execute_with_logging(
                q, params, conn,
                lambda q2, p2: conn.execute(q2, p2))
            try:
                row = await cursor.fetchone()
                if not row:
                    return default
                val = row[0]
                return val if val is not None else default
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass

    async def execute(self, query: str, params: tuple = ()) -> int:
        params = _normalize_params(params)

        async def _exec(q, p):
            async with self.connection() as conn:
                return await self._execute_with_conn(conn, q, *p)
        try:
            return await asyncio.wait_for(
                self._execute_with_retry(query, params, _exec),
                timeout=self._query_timeout)
        except asyncio.TimeoutError:
            logger.error(f"❌ timeout execute: {query[:100]}")
            raise

    async def fetchone(self, query: str, params: tuple = ()):
        params = _normalize_params(params)

        async def _exec(q, p):
            async with self.connection() as conn:
                return await self._fetchone_with_conn(conn, q, *p)
        try:
            return await asyncio.wait_for(
                self._execute_with_retry(query, params, _exec),
                timeout=self._query_timeout)
        except asyncio.TimeoutError:
            logger.error(f"❌ timeout fetchone: {query[:100]}")
            raise

    async def fetchall(self, query: str, params: tuple = ()):
        params = _normalize_params(params)

        async def _exec(q, p):
            async with self.connection() as conn:
                return await self._fetchall_with_conn(conn, q, *p)
        try:
            return await asyncio.wait_for(
                self._execute_with_retry(query, params, _exec),
                timeout=self._query_timeout)
        except asyncio.TimeoutError:
            logger.error(f"❌ timeout fetchall: {query[:100]}")
            raise

    async def fetchval(
        self, query: str, params: tuple = (), default=None,
    ):
        params = _normalize_params(params)

        async def _exec(q, p):
            async with self.connection() as conn:
                return await self._fetchval_with_conn(
                    conn, q, *p, default=default)
        try:
            return await asyncio.wait_for(
                self._execute_with_retry(query, params, _exec),
                timeout=self._query_timeout)
        except asyncio.TimeoutError:
            logger.error(f"❌ timeout fetchval: {query[:100]}")
            raise

    async def executemany(
        self, query: str, params_list: List[tuple],
    ) -> int:
        if not params_list:
            return 0
        if not isinstance(params_list, (list, tuple)):
            raise TypeError(
                f"executemany: params_list must be list/tuple, "
                f"got {type(params_list).__name__}. "
                "Did you mean `execute` for a single param set?")
        first = params_list[0]
        if not isinstance(first, (tuple, list, dict)):
            raise TypeError(
                f"executemany: items must be tuple/list/dict, "
                f"got {type(first).__name__}. "
                f"Did you mean `execute(q, (p1, p2, ...))` "
                "for a single param set?")
        try:
            async with self.connection() as conn:
                return await asyncio.wait_for(
                    self._executemany_with_conn(
                        conn, query, params_list),
                    timeout=self._query_timeout)
        except asyncio.TimeoutError:
            logger.error(f"❌ timeout executemany: {query[:100]}")
            raise

    async def _get_user_lock(self, user_id: int) -> asyncio.Lock:
        async with self._user_locks_lock:
            existing = self._user_locks.get(user_id)
            if existing is not None:
                self._user_locks.move_to_end(user_id)
                self._user_locks_last_access[user_id] = time.monotonic()
                return existing
            if len(self._user_locks) >= self._MAX_USER_LOCKS:
                target = max(1, self._MAX_USER_LOCKS // 4)
                evicted = 0
                keys_to_del: List[int] = []
                for uid, lock in self._user_locks.items():
                    if evicted >= target:
                        break
                    if not lock.locked():
                        keys_to_del.append(uid)
                        evicted += 1
                for uid in keys_to_del:
                    self._user_locks.pop(uid, None)
                    self._user_locks_last_access.pop(uid, None)
                if len(self._user_locks) >= self._MAX_USER_LOCKS:
                    if not self._overflow_user_lock_warned:
                        logger.warning(
                            f"⚠️ user_locks تجاوز الحد "
                            f"({len(self._user_locks)}/"
                            f"{self._MAX_USER_LOCKS}) — يسمح بالنمو")
                        self._overflow_user_lock_warned = True
            new_lock = asyncio.Lock()
            self._user_locks[user_id] = new_lock
            self._user_locks_last_access[user_id] = time.monotonic()
            return new_lock

    async def _get_channel_lock(
        self, channel_db_id: int,
    ) -> asyncio.Lock:
        async with self._channel_locks_lock:
            existing = self._channel_locks.get(channel_db_id)
            if existing is not None:
                self._channel_locks.move_to_end(channel_db_id)
                self._channel_locks_last_access[channel_db_id] = \
                    time.monotonic()
                return existing
            if len(self._channel_locks) >= self._MAX_CHANNEL_LOCKS:
                target = max(1, self._MAX_CHANNEL_LOCKS // 5)
                evicted = 0
                keys_to_del: List[int] = []
                for cid, lock in self._channel_locks.items():
                    if evicted >= target:
                        break
                    if not lock.locked():
                        keys_to_del.append(cid)
                        evicted += 1
                for cid in keys_to_del:
                    self._channel_locks.pop(cid, None)
                    self._channel_locks_last_access.pop(cid, None)
            new_lock = asyncio.Lock()
            self._channel_locks[channel_db_id] = new_lock
            self._channel_locks_last_access[channel_db_id] = \
                time.monotonic()
            return new_lock

    async def _get_group_lock(self, chat_id: int) -> asyncio.Lock:
        async with self._group_locks_lock:
            existing = self._group_locks.get(chat_id)
            if existing is not None:
                self._group_locks.move_to_end(chat_id)
                self._group_locks_last_access[chat_id] = time.monotonic()
                return existing
            if len(self._group_locks) >= self._MAX_GROUP_LOCKS:
                target = max(1, self._MAX_GROUP_LOCKS // 5)
                evicted = 0
                keys_to_del: List[int] = []
                for cid, lock in self._group_locks.items():
                    if evicted >= target:
                        break
                    if not lock.locked():
                        keys_to_del.append(cid)
                        evicted += 1
                for cid in keys_to_del:
                    self._group_locks.pop(cid, None)
                    self._group_locks_last_access.pop(cid, None)
            new_lock = asyncio.Lock()
            self._group_locks[chat_id] = new_lock
            self._group_locks_last_access[chat_id] = time.monotonic()
            return new_lock

    async def _get_penalty_lock(
        self, user_id: int, chat_id: int,
    ) -> asyncio.Lock:
        key = (user_id, chat_id)
        async with self._penalty_locks_lock:
            existing = self._penalty_locks.get(key)
            if existing is not None:
                self._penalty_locks.move_to_end(key)
                self._penalty_locks_last_access[key] = time.monotonic()
                return existing
            if len(self._penalty_locks) >= self._MAX_PENALTY_LOCKS:
                target = max(1, self._MAX_PENALTY_LOCKS // 5)
                evicted = 0
                keys_to_del: List[Tuple[int, int]] = []
                for k, lock in self._penalty_locks.items():
                    if evicted >= target:
                        break
                    if not lock.locked():
                        keys_to_del.append(k)
                        evicted += 1
                for k in keys_to_del:
                    self._penalty_locks.pop(k, None)
                    self._penalty_locks_last_access.pop(k, None)
                if len(self._penalty_locks) >= self._MAX_PENALTY_LOCKS:
                    if not self._overflow_lock_warned:
                        logger.warning(
                            f"⚠️ penalty_locks ممتلئ "
                            f"({self._MAX_PENALTY_LOCKS}) — "
                            f"التحويل إلى overflow lock مشترك")
                        self._overflow_lock_warned = True
                    return self._overflow_penalty_lock
            new_lock = asyncio.Lock()
            self._penalty_locks[key] = new_lock
            self._penalty_locks_last_access[key] = time.monotonic()
            return new_lock

    async def cleanup_user_locks(
        self, max_idle_seconds: int = 3600,
    ) -> int:
        try:
            async with self._user_locks_lock:
                now = time.monotonic()
                to_remove = []
                for uid, ts in list(
                        self._user_locks_last_access.items()):
                    if now - ts > max_idle_seconds:
                        lock = self._user_locks.get(uid)
                        if lock and not lock.locked():
                            to_remove.append(uid)
                for uid in to_remove:
                    self._user_locks.pop(uid, None)
                    self._user_locks_last_access.pop(uid, None)
                if len(self._user_locks) < self._MAX_USER_LOCKS:
                    self._overflow_user_lock_warned = False
                return len(to_remove)
        except Exception as e:
            logger.error(f"❌ cleanup_user_locks: {e}")
            return 0

    async def cleanup_channel_locks(
        self, max_idle_seconds: int = 3600,
    ) -> int:
        try:
            async with self._channel_locks_lock:
                now = time.monotonic()
                to_remove = []
                for cid, ts in list(
                        self._channel_locks_last_access.items()):
                    if now - ts > max_idle_seconds:
                        lock = self._channel_locks.get(cid)
                        if lock and not lock.locked():
                            to_remove.append(cid)
                for cid in to_remove:
                    self._channel_locks.pop(cid, None)
                    self._channel_locks_last_access.pop(cid, None)
                return len(to_remove)
        except Exception as e:
            logger.error(f"❌ cleanup_channel_locks: {e}")
            return 0

    async def cleanup_group_locks(
        self, max_idle_seconds: int = 3600,
    ) -> int:
        try:
            async with self._group_locks_lock:
                now = time.monotonic()
                to_remove = []
                for cid, ts in list(
                        self._group_locks_last_access.items()):
                    if now - ts > max_idle_seconds:
                        lock = self._group_locks.get(cid)
                        if lock and not lock.locked():
                            to_remove.append(cid)
                for cid in to_remove:
                    self._group_locks.pop(cid, None)
                    self._group_locks_last_access.pop(cid, None)
                return len(to_remove)
        except Exception as e:
            logger.error(f"❌ cleanup_group_locks: {e}")
            return 0

    async def cleanup_penalty_locks(
        self, max_idle_seconds: int = 3600,
    ) -> int:
        try:
            async with self._penalty_locks_lock:
                now = time.monotonic()
                to_remove = []
                for key, ts in list(
                        self._penalty_locks_last_access.items()):
                    if now - ts > max_idle_seconds:
                        lock = self._penalty_locks.get(key)
                        if lock and not lock.locked():
                            to_remove.append(key)
                for key in to_remove:
                    self._penalty_locks.pop(key, None)
                    self._penalty_locks_last_access.pop(key, None)
                if len(self._penalty_locks) < self._MAX_PENALTY_LOCKS:
                    self._overflow_lock_warned = False
                return len(to_remove)
        except Exception as e:
            logger.error(f"❌ cleanup_penalty_locks: {e}")
            return 0

    async def _auto_cleanup_locks(self):
        while True:
            try:
                await self.cleanup_user_locks()
                await self.cleanup_channel_locks()
                await self.cleanup_group_locks()
                await self.cleanup_penalty_locks()
                try:
                    if len(self._conn_last_used) > 1000:
                        now = time.monotonic()
                        stale = [
                            k for k, ts in list(
                                self._conn_last_used.items())
                            if now - ts > 3600
                        ]
                        for k in stale:
                            try:
                                self._conn_last_used.pop(k, None)
                            except (TypeError, KeyError):
                                pass
                except Exception:
                    pass
            except asyncio.CancelledError:
                logger.info("🛑 cleanup مُلغى")
                break
            except Exception as e:
                logger.error(f"❌ _auto_cleanup_locks: {e}")
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                break

    async def _create_tables(self, conn=None):
        if not TABLES_MODULE_AVAILABLE:
            raise RuntimeError("❌ database_tables.py غير متاح")

        async def _do_all(c):
            target_conn = (
                _MySQLConnectionAdapter(c) if USE_MYSQL else c
            )
            if USE_POSTGRES:
                await create_tables_postgres(target_conn, logger, TimeUtils)
                logger.info("✅ جداول PG")
            elif USE_MYSQL:
                await create_tables_mysql(target_conn, logger, TimeUtils)
                logger.info("✅ جداول MySQL")
            else:
                await create_tables_sqlite(target_conn, logger, TimeUtils)
                logger.info("✅ جداول SQLite")
            if hasattr(self, "ensure_settings_unique_constraint"):
                try:
                    fn = self.ensure_settings_unique_constraint
                    sig = inspect.signature(fn)
                    if "conn" in sig.parameters:
                        await fn(conn=target_conn)
                    else:
                        await fn()
                    logger.info("✅ UNIQUE settings.key")
                except Exception as e:
                    logger.warning(f"⚠️ UNIQUE settings: {e}")

        if conn is not None:
            await _do_all(conn)
        else:
            async with self.connection() as c:
                await _do_all(c)

    async def _migrate_schema(self, conn):
        if USE_MYSQL:
            try:
                await self._execute_with_conn(
                    conn, "SET SESSION FOREIGN_KEY_CHECKS=0"
                )
            except Exception:
                pass
        try:
            migrations = _MIGRATIONS_TYPES
            t_fetch = time.monotonic()
            all_columns = await self._fetch_all_columns_map(
                conn, list(migrations.keys()))
            fetch_elapsed = time.monotonic() - t_fetch
            total_added = 0
            tables_processed = 0
            for table, columns in migrations.items():
                try:
                    existing = all_columns.get(table, set())
                    missing = [
                        (col, typ) for col, typ in columns
                        if col not in existing
                    ]
                    if not missing:
                        continue
                    added = await self._execute_batch_migrations(
                        conn, table, missing)
                    total_added += added
                    tables_processed += 1
                except Exception as e:
                    logger.warning(f"⚠️ {table}: {e}")

            # Batch migration helpers may log DDL failures instead of raising.
            # Re-read the schema and refuse to mark bootstrap complete while
            # any declared migration column is still missing.
            migrated_columns = await self._fetch_all_columns_map(
                conn, list(migrations.keys())
            )
            missing_migration_columns = {
                table: sorted(
                    col for col, _ in columns
                    if col not in migrated_columns.get(table, set())
                )
                for table, columns in migrations.items()
                if any(
                    col not in migrated_columns.get(table, set())
                    for col, _ in columns
                )
            }
            if missing_migration_columns:
                raise RuntimeError(
                    "Required schema migrations missing: "
                    f"{missing_migration_columns}"
                )

            # Verify payment-term snapshot columns after batch migrations.
            # The batch helper can log DDL errors instead of raising.
            required_payment_columns = {
                "invoices": {"duration_days"},
                "gift_codes": {"invoice_number", "duration_days"},
            }
            payment_columns = await self._fetch_all_columns_map(
                conn, list(required_payment_columns)
            )
            missing_payment_columns = {
                table: sorted(columns - payment_columns.get(table, set()))
                for table, columns in required_payment_columns.items()
                if columns - payment_columns.get(table, set())
            }
            if missing_payment_columns:
                raise RuntimeError(
                    "Required payment snapshot migrations missing: "
                    f"{missing_payment_columns}"
                )

            # The moderation counter depends on this additive column. Do not
            # continue startup with a partially migrated legacy table: later
            # counter queries would fail and silently disable penalty checks.
            violation_columns = await self._fetch_all_columns_map(
                conn, ["user_violations"]
            )
            required_violation_columns = {
                "counter_version", "penalty_cycle_claimed"
            }
            missing_violation_columns = (
                required_violation_columns
                - violation_columns.get("user_violations", set())
            )
            if missing_violation_columns:
                raise RuntimeError(
                    "Required moderation counter migrations missing: "
                    f"user_violations.{sorted(missing_violation_columns)}"
                )

            # Legacy rows did not store term snapshots. Preserve the best
            # available terms at migration time; subsequent plan edits cannot
            # change an existing invoice or gift code.
            plan_columns = await self._fetch_all_columns_map(conn, ["plans"])
            if plan_columns.get("plans"):
                await self._execute_with_conn(
                    conn,
                    "UPDATE invoices SET duration_days = ("
                    "SELECT duration_days FROM plans "
                    "WHERE plans.id = invoices.plan_id"
                    ") WHERE duration_days IS NULL AND EXISTS ("
                    "SELECT 1 FROM plans WHERE plans.id = invoices.plan_id"
                    ")"
                )
                await self._execute_with_conn(
                    conn,
                    "UPDATE gift_codes SET duration_days = ("
                    "SELECT duration_days FROM plans "
                    "WHERE plans.id = gift_codes.plan_id"
                    ") WHERE duration_days IS NULL AND EXISTS ("
                    "SELECT 1 FROM plans WHERE plans.id = gift_codes.plan_id"
                    ")"
                )

            # One gift code per paid invoice. The column is added by
            # _MIGRATIONS_TYPES; this index is portable and idempotent.
            try:
                if USE_MYSQL:
                    if not await self._index_exists(
                        conn, "gift_codes", "idx_gift_codes_invoice_number"
                    ):
                        await self._execute_with_conn(
                            conn,
                            "CREATE UNIQUE INDEX idx_gift_codes_invoice_number "
                            "ON gift_codes(invoice_number)"
                        )
                else:
                    await conn.execute(
                        "CREATE UNIQUE INDEX IF NOT EXISTS "
                        "idx_gift_codes_invoice_number "
                        "ON gift_codes(invoice_number)"
                    )
            except Exception as index_e:
                logger.warning(
                    "⚠️ gift_codes invoice index migration: %s", index_e
                )
                raise

            # Durable payment notifications. This additive migration is
            # required before payment handlers can commit a paid entitlement.
            if USE_POSTGRES:
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS payment_notification_outbox (
                        id BIGSERIAL PRIMARY KEY,
                        event_key TEXT NOT NULL UNIQUE,
                        user_id BIGINT NOT NULL,
                        message TEXT NOT NULL,
                        parse_mode TEXT,
                        status TEXT NOT NULL DEFAULT 'pending',
                        attempts INTEGER NOT NULL DEFAULT 0,
                        next_attempt_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        locked_until TIMESTAMP,
                        claim_token VARCHAR(64),
                        last_error TEXT,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        sent_at TIMESTAMP
                    )
                """)
                await conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_payment_notification_outbox_due "
                    "ON payment_notification_outbox(status, next_attempt_at, locked_until)"
                )
            elif USE_MYSQL:
                await self._execute_with_conn(conn, """
                    CREATE TABLE IF NOT EXISTS payment_notification_outbox (
                        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                        event_key VARCHAR(191) NOT NULL UNIQUE,
                        user_id BIGINT NOT NULL,
                        message TEXT NOT NULL,
                        parse_mode VARCHAR(32),
                        status VARCHAR(16) NOT NULL DEFAULT 'pending',
                        attempts INTEGER NOT NULL DEFAULT 0,
                        next_attempt_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        locked_until DATETIME NULL,
                        claim_token VARCHAR(64),
                        last_error TEXT,
                        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        sent_at DATETIME NULL,
                        KEY idx_payment_notification_outbox_due
                            (status, next_attempt_at, locked_until)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """)
                if not await self._index_exists(
                    conn, "payment_notification_outbox",
                    "idx_payment_notification_outbox_due",
                ):
                    await self._execute_with_conn(
                        conn,
                        "CREATE INDEX idx_payment_notification_outbox_due "
                        "ON payment_notification_outbox"
                        "(status, next_attempt_at, locked_until)",
                    )
            else:
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS payment_notification_outbox (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        event_key TEXT NOT NULL UNIQUE,
                        user_id INTEGER NOT NULL,
                        message TEXT NOT NULL,
                        parse_mode TEXT,
                        status TEXT NOT NULL DEFAULT 'pending',
                        attempts INTEGER NOT NULL DEFAULT 0,
                        next_attempt_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        locked_until TEXT,
                        claim_token TEXT,
                        last_error TEXT,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        sent_at TEXT
                    )
                """)
                await conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_payment_notification_outbox_due "
                    "ON payment_notification_outbox(status, next_attempt_at, locked_until)"
                )

            if not await _table_exists(conn, "payment_notification_outbox"):
                raise RuntimeError(
                    "Required migration missing: payment_notification_outbox"
                )

            if total_added > 0:
                logger.info(
                    f"⚡ الترحيل: +{total_added} عمود "
                    f"في {tables_processed} جدول "
                    f"(fetch={fetch_elapsed:.2f}s)")
            await self._ensure_text_hash_column(conn)
            await self._ensure_bigint_ids(conn)
            try:
                await self._migrate_delete_penalty_type(conn)
            except Exception as e:
                logger.warning(
                    f"⚠️ _migrate_delete_penalty_type: {e}")
            self._group_security_columns_cache = None
            _UNIQUE_CACHE.clear()
            _CONFLICT_TARGET_CACHE.clear()
            logger.debug(
                "🔄 v7.7.73: _UNIQUE_CACHE + _CONFLICT_TARGET_CACHE "
                "فُرِّغا بعد migrations")
        finally:
            if USE_MYSQL:
                try:
                    await self._execute_with_conn(
                        conn, "SET SESSION FOREIGN_KEY_CHECKS=1"
                    )
                except Exception:
                    pass

    async def _index_exists(self, conn, table, idx_name) -> bool:
        if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", table) or \
           not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", idx_name):
            return False
        try:
            if USE_POSTGRES:
                row = await conn.fetchval(
                    "SELECT (i.indisvalid AND i.indisready) "
                    "FROM pg_index i "
                    "JOIN pg_class c ON c.oid = i.indexrelid "
                    "WHERE c.relname = $1 "
                    "AND i.indrelid = to_regclass($2)",
                    idx_name, table)
                return row is True
            elif USE_MYSQL:
                if not await _table_exists(conn, table):
                    return False
                cursor = await conn.cursor()
                try:
                    await cursor.execute(
                        "SELECT 1 FROM information_schema.STATISTICS "
                        "WHERE table_schema = DATABASE() "
                        "AND table_name = %s AND index_name = %s",
                        (table, idx_name))
                    row = await cursor.fetchone()
                    return row is not None
                finally:
                    await cursor.close()
            else:
                cursor = await conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='index' AND name=?",
                    (idx_name,))
                try:
                    row = await cursor.fetchone()
                    return row is not None
                finally:
                    try:
                        await cursor.close()
                    except Exception:
                        pass
        except Exception:
            return False

    async def _create_secondary_indexes(self, indexes):
        if not indexes:
            return
        if not USE_POSTGRES:
            logger.debug(
                "⏩ _create_secondary_indexes: تخطي (ليست PostgreSQL)")
            return
        if self._in_bootstrap_tx:
            logger.debug(
                f"⏸️ _create_secondary_indexes: تأجيل "
                f"{len(indexes)} فهرس إلى ما بعد commit")
            self._pending_secondary_indexes.extend(indexes)
            return
        try:
            async with self.connection() as conn:
                created = skipped = failed = 0
                for table, idx_name, create_sql in indexes:
                    try:
                        if await self._index_exists(
                                conn, table, idx_name):
                            skipped += 1
                            continue
                        try:
                            invalid = await conn.fetchval(
                                "SELECT NOT (i.indisvalid "
                                "             AND i.indisready) "
                                "FROM pg_index i "
                                "JOIN pg_class c "
                                "  ON c.oid = i.indexrelid "
                                "WHERE c.relname = $1 "
                                "AND i.indrelid = "
                                "    to_regclass($2)",
                                idx_name, table)
                            if invalid is True:
                                logger.warning(
                                    f"⚠️ حذف فهرس معطوب "
                                    f"{idx_name} على {table} "
                                    f"قبل إعادة الإنشاء")
                                await conn.execute(
                                    f"DROP INDEX CONCURRENTLY "
                                    f"IF EXISTS {idx_name}")
                        except Exception as _inv_e:
                            logger.debug(
                                f"فحص فهرس معطوب "
                                f"{idx_name}: {_inv_e}")
                        await conn.execute(create_sql)
                        created += 1
                    except Exception as e:
                        msg = str(e).lower()
                        if "duplicate" in msg or \
                           "already exists" in msg:
                            skipped += 1
                        else:
                            failed += 1
                logger.info(
                    f"📊 فهارس: ✅{created} ⏭️{skipped} ❌{failed}")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"❌ فهارس: {e}")

    async def _ensure_user_exists(
        self,
        user_id: int,
        username: str = "",
        first_name: str = "",
        auto_register: bool = True,
    ) -> bool:
        now = time.monotonic()
        cached_ts = _USER_EXISTS_CACHE.get(user_id)
        if cached_ts is not None and \
                (now - cached_ts) < _USER_EXISTS_CACHE_TTL:
            return True
        try:
            exists = await self.fetchval(
                "SELECT 1 FROM users WHERE user_id = ?", (user_id,))
            if exists:
                async with _USER_EXISTS_CACHE_LOCK:
                    _USER_EXISTS_CACHE[user_id] = now
                return True
            if not auto_register:
                logger.warning(
                    f"⚠️ المستخدم {user_id} غير موجود")
                return False
            logger.info(f"ℹ️ تسجيل تلقائي {user_id}")
            ok = await self.register_user(
                user_id=user_id,
                username=username or "",
                first_name=first_name or "",
                force=True)
            if ok:
                async with _USER_EXISTS_CACHE_LOCK:
                    _USER_EXISTS_CACHE[user_id] = time.monotonic()
            return ok
        except Exception as e:
            logger.error(f"❌ _ensure_user_exists({user_id}): {e}")
            return False

    async def invalidate_user_exists_cache(self, user_id: int) -> None:
        try:
            async with _USER_EXISTS_CACHE_LOCK:
                _USER_EXISTS_CACHE.pop(user_id, None)
        except Exception as e:
            logger.debug(
                f"invalidate_user_exists_cache({user_id}): {e}")

    async def _ensure_group_exists(
        self,
        chat_id: int,
        chat_name: str = "",
        added_by: Optional[int] = None,
        auto_register: bool = True,
    ) -> bool:
        try:
            row = await self.fetchone(
                "SELECT chat_name FROM bot_groups WHERE chat_id = ?",
                (chat_id,))
            if row:
                cur_name = (row.get("chat_name") or "").strip()
                new_name = (chat_name or "").strip()
                if new_name and new_name != cur_name:
                    try:
                        await self.execute(
                            "UPDATE bot_groups SET chat_name = ? "
                            "WHERE chat_id = ?",
                            (new_name, chat_id))
                        if CACHE_AVAILABLE:
                            try:
                                await groups_cache.invalidate(chat_id)
                            except Exception:
                                pass
                    except Exception as ue:
                        logger.debug(
                            f"_ensure_group_exists update name: {ue}")
                return True
            if not auto_register:
                logger.warning(f"⚠️ المجموعة {chat_id} غير موجودة")
                return False
            now = TimeUtils.utc_now()
            if USE_POSTGRES:
                sql = (
                    "INSERT INTO bot_groups "
                    "(chat_id, chat_name, added_by, added_at, banned) "
                    "VALUES (?, ?, ?, ?, 0) "
                    "ON CONFLICT (chat_id) DO NOTHING")
            elif USE_MYSQL:
                sql = (
                    "INSERT IGNORE INTO bot_groups "
                    "(chat_id, chat_name, added_by, added_at, banned) "
                    "VALUES (?, ?, ?, ?, 0)")
            else:
                sql = (
                    "INSERT OR IGNORE INTO bot_groups "
                    "(chat_id, chat_name, added_by, added_at, banned) "
                    "VALUES (?, ?, ?, ?, 0)")
            await self.execute(
                sql, (chat_id, chat_name or str(chat_id), added_by, now))
            if CACHE_AVAILABLE:
                try:
                    await groups_cache.invalidate(chat_id)
                except Exception:
                    pass
            return True
        except Exception as e:
            logger.error(
                f"❌ _ensure_group_exists({chat_id}): {e}")
            return False

    async def _init_default_data(self, conn):
        default_plans = [
            {"name": "تجربة", "description": "تجربة مجانية",
             "price": 0, "duration_days": 20,
             "max_channels": 100, "max_posts": 200,
             "features": '{"auto_publish":true,"security":true}',
             "is_gift": 0},
            {"name": "يوم", "description": "باقة يوم",
             "price": 5, "duration_days": 1,
             "max_channels": 1, "max_posts": 50,
             "features": '{"auto_publish":true}', "is_gift": 0},
            {"name": "أسبوع", "description": "باقة 7 أيام",
             "price": 25, "duration_days": 7,
             "max_channels": 3, "max_posts": 300,
             "features": '{"auto_publish":true,"security":true}',
             "is_gift": 0},
            {"name": "شهر", "description": "باقة 30 يوم",
             "price": 75, "duration_days": 30,
             "max_channels": 10, "max_posts": 1500,
             "features": '{"auto_publish":true,"security":true,"support":true}',
             "is_gift": 0},
            {"name": "3 أشهر", "description": "باقة 90 يوم",
             "price": 200, "duration_days": 90,
             "max_channels": 25, "max_posts": 5000,
             "features": '{"auto_publish":true,"security":true,"support":true,"analytics":true}',
             "is_gift": 0},
            {"name": "سنة", "description": "باقة 365 يوم",
             "price": 700, "duration_days": 365,
             "max_channels": 100, "max_posts": 99999,
             "features": '{"auto_publish":true,"security":true,"support":true,"analytics":true,"priority":true}',
             "is_gift": 0},
            {"name": "هدية شهر", "description": "كود هدية 30 يوم",
             "price": 75, "duration_days": 30,
             "max_channels": 100, "max_posts": 1500,
             "features": '{}', "is_gift": 1},
        ]
        now_dt = TimeUtils.utc_now()
        names = [p["name"] for p in default_plans]
        existing_names: Set[str] = set()
        try:
            if USE_POSTGRES:
                rows = await conn.fetch(
                    "SELECT name FROM plans "
                    "WHERE name = ANY($1::text[])", names)
                existing_names = {r["name"] for r in rows}
            elif USE_MYSQL:
                cursor = await conn.cursor()
                try:
                    placeholders = ",".join(["%s"] * len(names))
                    await cursor.execute(
                        "SELECT name FROM plans "
                        "WHERE name IN ({})".format(placeholders), names)
                    existing_names = {
                        r[0] for r in await cursor.fetchall()}
                finally:
                    await cursor.close()
            else:
                placeholders = ",".join(["?"] * len(names))
                cursor = await conn.execute(
                    "SELECT name FROM plans "
                    "WHERE name IN ({})".format(placeholders), names)
                try:
                    existing_names = {
                        r[0] for r in await cursor.fetchall()}
                finally:
                    try:
                        await cursor.close()
                    except Exception:
                        pass
        except Exception as e:
            logger.warning(f"⚠️ fetch existing plans: {e}")
        to_insert = [p for p in default_plans
                     if p["name"] not in existing_names]
        if to_insert:
            for p in to_insert:
                try:
                    if USE_POSTGRES:
                        await self._execute_with_conn(
                            conn,
                            """INSERT INTO plans
                               (name, description, price, currency,
                                duration_days, max_channels, max_posts,
                                features, is_active, is_gift, created_at)
                               SELECT $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11
                               WHERE NOT EXISTS (
                                   SELECT 1 FROM plans WHERE name = $1
                               )""",
                            p["name"], p["description"], p["price"],
                            "XTR", p["duration_days"],
                            p["max_channels"], p["max_posts"],
                            p["features"], 1, p["is_gift"], now_dt)
                    elif USE_MYSQL:
                        await self._execute_with_conn(
                            conn,
                            """INSERT INTO plans
                               (name, description, price, currency,
                                duration_days, max_channels, max_posts,
                                features, is_active, is_gift, created_at)
                               SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
                               FROM DUAL
                               WHERE NOT EXISTS (
                                   SELECT 1 FROM plans WHERE name = %s
                               )""",
                            p["name"], p["description"], p["price"],
                            "XTR", p["duration_days"],
                            p["max_channels"], p["max_posts"],
                            p["features"], 1, p["is_gift"], now_dt,
                            p["name"])
                    else:
                        await self._execute_with_conn(
                            conn,
                            """INSERT INTO plans
                               (name, description, price, currency,
                                duration_days, max_channels, max_posts,
                                features, is_active, is_gift, created_at)
                               SELECT ?,?,?,?,?,?,?,?,?,?,?
                               WHERE NOT EXISTS (
                                   SELECT 1 FROM plans WHERE name = ?
                               )""",
                            p["name"], p["description"], p["price"],
                            "XTR", p["duration_days"],
                            p["max_channels"], p["max_posts"],
                            p["features"], 1, p["is_gift"], now_dt,
                            p["name"])
                except Exception as pe:
                    logger.warning(
                        f"⚠️ insert plan {p['name']}: {pe}")
            logger.info(f"✅ عولج {len(to_insert)} باقة")
        # Migrate only the legacy default trial plan. Keep owner-defined
        # durations and descriptions unchanged.
        trial_plan = next(
            (p for p in default_plans if p["name"] == "تجربة" and p["price"] == 0),
            None,
        )
        if trial_plan is not None:
            try:
                await self._execute_with_conn(
                    conn,
                    "UPDATE plans SET duration_days = ? "
                    "WHERE name = ? AND price = 0 AND duration_days = 30",
                    trial_plan["duration_days"], trial_plan["name"],
                )
                await self._execute_with_conn(
                    conn,
                    "UPDATE plans SET description = ? "
                    "WHERE name = ? AND price = 0 AND description = ?",
                    trial_plan["description"], trial_plan["name"],
                    "تجربة مجانية 30 يوم",
                )
            except Exception as migration_error:
                logger.warning(
                    "⚠️ تعذر ترحيل باقة التجربة القديمة: %s",
                    migration_error,
                )

        # Existing plans may have been customized by the owner/admin.
        # Never overwrite their limits during startup; only insert missing defaults.
        if existing_names:
            logger.info(
                "ℹ️ الحفاظ على إعدادات %d باقة موجودة دون تعديل",
                len(existing_names),
            )

    def _safety_check_mass_delete(
        self, kind: str, existing_count: int, to_delete_count: int,
    ) -> Tuple[bool, str]:
        if to_delete_count <= 0:
            return True, "no_deletions"
        if to_delete_count < IMPORT_MASS_DELETE_MIN_ABSOLUTE:
            return True, "below_absolute_min"
        if existing_count > 0:
            ratio = to_delete_count / existing_count
            if ratio > IMPORT_MASS_DELETE_MAX_RATIO:
                return False, (
                    f"ratio_too_high:{to_delete_count}/{existing_count}"
                    f"={ratio:.2%} > {IMPORT_MASS_DELETE_MAX_RATIO:.0%}")
        return True, "ok"

    async def _import_banned_words(self, conn):
        try:
            import banned_words
            BANNED_WORDS = getattr(banned_words, "BANNED_WORDS", [])
            if not BANNED_WORDS:
                logger.info("ℹ️ banned_words.py فارغ — لا تغيير")
                return
            normalized_words: Set[str] = set()
            for w in BANNED_WORDS:
                w_str = str(w).strip().lower()
                if 2 <= len(w_str) <= 100:
                    normalized_words.add(w_str)
            if not normalized_words:
                logger.info("ℹ️ لا كلمات صالحة بعد التوحيد")
                return
            words_snapshot = json.dumps(
                sorted(normalized_words), ensure_ascii=False)
            current_hash = hashlib.sha256(
                words_snapshot.encode("utf-8")).hexdigest()
            stored_hash = await self._fetchval_with_conn(
                conn, _sql_get_setting_value(), "banned_words_hash")
            if stored_hash == current_hash:
                logger.info(
                    "ℹ️ banned_words.py لم يتغيّر — تخطي المزامنة "
                    "(كلمات البوت محفوظة)")
                return
            existing_rows = await self._fetchall_with_conn(
                conn,
                "SELECT word FROM banned_words "
                "WHERE chat_id = ? AND added_by = ?",
                GLOBAL_CHAT_ID, IMPORT_MARKER_ADDED_BY)
            existing_file_words: Set[str] = {
                (row.get("word") or "").strip().lower()
                for row in (existing_rows or [])
                if row.get("word")
            }
            to_delete = existing_file_words - normalized_words
            to_insert = normalized_words - existing_file_words
            if to_delete:
                logger.info(
                    f"🔍 BW-FIX-1: كلمات من الملف ستُحذف من DB "
                    f"(المصدر): {len(to_delete)} — "
                    f"(كلمات البوت added_by≠0 محفوظة)")
            if to_insert:
                logger.info(
                    f"🔍 BW-FIX-1: كلمات جديدة في الملف: "
                    f"{len(to_insert)}")
            allowed, reason = self._safety_check_mass_delete(
                "banned_words",
                len(existing_file_words),
                len(to_delete))
            if not allowed:
                logger.error(
                    f"❌ banned_words: رفض الحذف الجماعي — {reason}. "
                    f"الحذف المحتمل: {len(to_delete)}/"
                    f"{len(existing_file_words)}. تخطي المزامنة.")
                return
            ts = TimeUtils.utc_now()
            had_failures = False
            deleted_count = 0
            if to_delete:
                delete_list = list(to_delete)
                batch_size = 400 if DB_TYPE == "sqlite" else 500
                for i in range(0, len(delete_list), batch_size):
                    batch = delete_list[i: i + batch_size]
                    placeholders = ",".join(["?"] * len(batch))
                    try:
                        rc = await self._execute_with_conn(
                            conn,
                            "DELETE FROM banned_words "
                            "WHERE chat_id = ? AND added_by = ? "
                            f"AND word IN ({placeholders})",
                            GLOBAL_CHAT_ID, IMPORT_MARKER_ADDED_BY,
                            *batch)
                        deleted_count += (
                            rc if isinstance(rc, int) and rc >= 0
                            else len(batch))
                    except Exception as de:
                        had_failures = True
                        logger.warning(
                            f"⚠️ حذف دفعة banned_words: {de}")
            inserted_count = 0
            if to_insert:
                insert_list = list(to_insert)
                batch_size = 500
                for i in range(0, len(insert_list), batch_size):
                    batch_words = insert_list[i: i + batch_size]
                    batch_params = [
                        (w, GLOBAL_CHAT_ID,
                         IMPORT_MARKER_ADDED_BY, ts)
                        for w in batch_words
                    ]
                    try:
                        rc = await self._executemany_with_conn(
                            conn,
                            """INSERT OR IGNORE INTO banned_words
                               (word, chat_id, added_by, added_at)
                               VALUES (?, ?, ?, ?)""",
                            batch_params)
                        inserted_count += (
                            rc if isinstance(rc, int) and rc >= 0
                            else len(batch_words))
                    except Exception as ie:
                        had_failures = True
                        logger.warning(
                            f"⚠️ إدراج دفعة banned_words: {ie}")
            if had_failures:
                logger.error(
                    "❌ banned_words: فشل جزئي — لن يُحدَّث hash "
                    "(ستُعاد المزامنة في التشغيل التالي)")
                return
            await self._upsert_setting(
                conn, "banned_words_hash", current_hash)
            if deleted_count or inserted_count:
                logger.info(
                    f"🔄 banned_words sync (BW-FIX-1): "
                    f"🗑️ -{deleted_count} (من الملف) | "
                    f"➕ +{inserted_count} (من الملف)")
            else:
                logger.info(
                    "ℹ️ banned_words: لا تغيير فعلي في DB")
            if CACHE_AVAILABLE:
                try:
                    await banned_words_cache.invalidate()
                except Exception:
                    pass
            try:
                import utils
                inv = getattr(
                    utils, "invalidate_banned_words_cache_async", None)
                if inv is not None:
                    await inv()
            except Exception as e:
                logger.debug(f"utils banned_words invalidate: {e}")
        except ImportError:
            pass
        except Exception as e:
            logger.error(f"❌ banned_words: {e}", exc_info=True)

    async def _import_auto_replies(self, conn):
        try:
            from auto_replies import AUTO_REPLIES
            if not AUTO_REPLIES:
                logger.info("ℹ️ auto_replies.py فارغ — لا تغيير")
                return
            if isinstance(AUTO_REPLIES, dict):
                auto_replies_list = [AUTO_REPLIES]
            elif isinstance(AUTO_REPLIES, (list, tuple)):
                auto_replies_list = AUTO_REPLIES
            else:
                return
            normalized: Dict[Tuple[int, str], Dict[str, Any]] = {}
            for item in auto_replies_list:
                try:
                    if isinstance(item, dict):
                        chat_id = int(item.get(
                            "chat_id", GLOBAL_CHAT_ID))
                        keyword = str(item.get(
                            "keyword", "")).strip().lower()
                        reply = item.get("reply", "")
                        reply_type = item.get("reply_type", "text")
                        media_id = item.get("reply_media_id")
                        buttons = item.get("reply_buttons")
                    elif isinstance(item, (list, tuple)):
                        if len(item) == 2 and isinstance(item[0], str):
                            chat_id = GLOBAL_CHAT_ID
                            keyword = str(item[0]).strip().lower()
                            reply = item[1]
                            reply_type = "text"
                            media_id = None
                            buttons = None
                        elif len(item) >= 3 and isinstance(item[0], int):
                            chat_id = item[0]
                            keyword = str(item[1]).strip().lower()
                            reply = item[2]
                            reply_type = (item[3]
                                          if len(item) > 3
                                          and isinstance(item[3], str)
                                          else "text")
                            media_id = (item[4] if len(item) > 4
                                        else None)
                            buttons = (item[5] if len(item) > 5
                                       else None)
                        else:
                            continue
                    else:
                        continue
                    if not keyword or \
                       reply_type not in self.VALID_REPLY_TYPES:
                        continue
                    normalized[(chat_id, keyword)] = {
                        "reply": reply,
                        "reply_type": reply_type,
                        "media_id": media_id,
                        "buttons": buttons,
                    }
                except Exception:
                    continue
            if not normalized:
                logger.info("ℹ️ لا ردود صالحة بعد التطبيع")
                return
            snapshot_items = sorted(
                (
                    k[0], k[1],
                    str(v.get("reply", "")),
                    str(v.get("reply_type", "text")),
                    str(v.get("media_id") or ""),
                    json.dumps(
                        v.get("buttons"),
                        ensure_ascii=False,
                        sort_keys=True,
                        default=str) if v.get("buttons") else "",
                )
                for k, v in normalized.items())
            snapshot = json.dumps(
                snapshot_items, ensure_ascii=False, default=str)
            current_hash = hashlib.sha256(
                snapshot.encode("utf-8")).hexdigest()
            stored_hash = await self._fetchval_with_conn(
                conn, _sql_get_setting_value(), "auto_replies_hash")
            if stored_hash == current_hash:
                logger.info(
                    "ℹ️ auto_replies.py لم يتغيّر — تخطي "
                    "(ردود البوت محفوظة)")
                return
            existing_rows = await self._fetchall_with_conn(
                conn,
                "SELECT chat_id, keyword FROM auto_replies "
                "WHERE added_by = ? AND chat_id = ?",
                IMPORT_MARKER_ADDED_BY, GLOBAL_CHAT_ID)
            existing_file_keys: Set[Tuple[int, str]] = set()
            for r in (existing_rows or []):
                kw = (r.get("keyword") or "").lower()
                if kw:
                    existing_file_keys.add((GLOBAL_CHAT_ID, kw))
            to_delete = existing_file_keys - set(normalized.keys())
            to_upsert = set(normalized.keys())
            allowed, reason = self._safety_check_mass_delete(
                "auto_replies",
                len(existing_file_keys),
                len(to_delete))
            if not allowed:
                logger.error(
                    f"❌ auto_replies: رفض الحذف الجماعي — {reason}. "
                    f"الحذف المحتمل: {len(to_delete)}/"
                    f"{len(existing_file_keys)}. تخطي المزامنة.")
                return
            had_failures = False
            deleted_count = 0
            if to_delete:
                for chat_id, keyword in to_delete:
                    try:
                        rc = await self._execute_with_conn(
                            conn,
                            "DELETE FROM auto_replies "
                            "WHERE chat_id = ? AND keyword = ? "
                            "AND added_by = ?",
                            chat_id, keyword, IMPORT_MARKER_ADDED_BY)
                        deleted_count += (
                            rc if isinstance(rc, int) and rc >= 0 else 1)
                    except Exception as de:
                        had_failures = True
                        logger.warning(
                            f"⚠️ حذف رد {keyword}: {de}")
            upserted_count = 0
            if to_upsert:
                upsert_list = list(to_upsert)
                batch_size = 100
                for i in range(0, len(upsert_list), batch_size):
                    batch_keys = upsert_list[i: i + batch_size]
                    batch_params = []
                    for key in batch_keys:
                        data = normalized[key]
                        batch_params.append((
                            key[0], key[1], data["reply"],
                            data["reply_type"],
                            data.get("media_id"),
                            data.get("buttons"),
                            TimeUtils.utc_now(), 1,
                            IMPORT_MARKER_ADDED_BY,
                        ))
                    try:
                        rc = await self._executemany_with_conn(
                            conn,
                            """INSERT INTO auto_replies
                               (chat_id, keyword, reply, reply_type,
                                reply_media_id, reply_buttons,
                                created_at, is_active, added_by,
                                usage_count)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                               ON CONFLICT (chat_id, keyword)
                               DO UPDATE SET
                                   reply = EXCLUDED.reply,
                                   reply_type = EXCLUDED.reply_type,
                                   reply_media_id = EXCLUDED.reply_media_id,
                                   reply_buttons = EXCLUDED.reply_buttons,
                                   is_active = 1""",
                            batch_params)
                        upserted_count += (
                            rc if isinstance(rc, int) and rc >= 0
                            else len(batch_keys))
                    except Exception as ie:
                        had_failures = True
                        logger.warning(
                            f"⚠️ upsert دفعة auto_replies: {ie}")
            if had_failures:
                logger.error(
                    "❌ auto_replies: فشل جزئي — لن يُحدَّث hash")
                return
            await self._upsert_setting(
                conn, "auto_replies_hash", current_hash)
            if deleted_count or upserted_count:
                logger.info(
                    f"🔄 auto_replies sync (BW-FIX-2): "
                    f"🗑️ -{deleted_count} (من الملف) | "
                    f"⬆️ ~{upserted_count} (من الملف)")
            if CACHE_AVAILABLE:
                try:
                    if hasattr(settings_cache, "auto_reply"):
                        await settings_cache.auto_reply.clear()
                except Exception:
                    pass
                try:
                    if hasattr(settings_cache, "invalidate_auto_reply"):
                        await settings_cache.invalidate_auto_reply()
                except Exception:
                    pass
        except ImportError:
            pass
        except Exception as e:
            logger.error(f"❌ auto_replies: {e}", exc_info=True)

    def _get_secondary_indexes(self) -> List[Tuple[str, str, str]]:
        # 🆕 v5.7.26 PERF-CLEANUP: حُذف 3 فهارس زائدة (subset من PRIMARY):
        #   - idx_user_penalties_user_status (user_id, status)
        #       ⊂ idx_penalties_user_chat_status_end (user_id, chat_id, status, end_time)
        #   - idx_auto_replies_chat_keyword (chat_id, keyword)
        #       ⊂ idx_auto_replies_lookup (chat_id, keyword, is_active)
        #   - idx_posts_channel_published_partial (channel_db_id) WHERE published=0
        #       ⊂ idx_posts_channel_unpub_fresh_created (channel_db_id, id) WHERE published=0
        # PostgreSQL يستخدم prefix matching، فالفهرس الأطول يخدم الاستعلامات
        # الأقصر. الفهارس المحذوفة كانت تُؤجَّل دائماً ثم تظهر ⏭️4 (skipped)
        # لأنها موجودة فعلاً بأسماء أخرى — عمل بلا نتيجة + كتابة زائدة.
        # المتبقي (idx_user_violations_user_chat) مفيد فعلاً لأن لا يوجد
        # فهرس PRIMARY بادئته (user_id, ...).
        return [
            ("user_violations",
             "idx_user_violations_user_chat",
             "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
             "idx_user_violations_user_chat "
             "ON user_violations(user_id, chat_id)"),
        ]

    def _compute_bootstrap_hash(self) -> str:
        data = {
            "schema": CURRENT_SCHEMA_VERSION,
            "bootstrap_data": self.BOOTSTRAP_DATA_VERSION,
            "migrations": _compute_migrations_signature(),
            "heavy_tables": list(HEAVY_TABLES_FOR_AUTOVACUUM),
            "small_tables": list(SMALL_TABLES_FOR_AUTOVACUUM),
        }
        return hashlib.sha256(
            json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()

    def _compute_text_hash(self, text: str) -> str:
        if not text:
            return ""
        return hashlib.sha256(
            str(text).encode("utf-8")).hexdigest()

    def _compute_tables_hash(self) -> str:
        parts = [f"tables_v{CURRENT_SCHEMA_VERSION}"]
        for fn_name, fn in (
            ("sqlite", create_tables_sqlite),
            ("postgres", create_tables_postgres),
            ("mysql", create_tables_mysql),
        ):
            if fn is None:
                continue
            try:
                src = inspect.getsource(fn)
                parts.append(
                    f"{fn_name}:"
                    f"{hashlib.sha256(src.encode()).hexdigest()}")
            except Exception as _he:
                try:
                    marker = (
                        f"{getattr(fn, '__module__', '?')}."
                        f"{getattr(fn, '__qualname__', fn_name)}")
                except Exception:
                    marker = fn_name
                logger.debug(
                    f"_compute_tables_hash: {fn_name} → "
                    f"getsource failed ({_he}) — using marker={marker}")
                parts.append(f"{fn_name}:fallback_{marker}")
        return hashlib.sha256(
            "|".join(parts).encode("utf-8")).hexdigest()

    def _compute_legacy_tables_hash(self) -> str:
        return hashlib.sha256(
            f"tables_v{CURRENT_SCHEMA_VERSION}".encode("utf-8")
        ).hexdigest()

    async def _ensure_serial_columns_postgres(self, conn) -> int:
        if not USE_POSTGRES:
            return 0

        fixed = 0
        skipped = 0
        errors = 0

        try:
            existing_rows = await conn.fetch(
                "SELECT table_name "
                "FROM information_schema.columns "
                "WHERE table_schema = current_schema() "
                "  AND column_name = 'id' "
                "  AND (column_default IS NULL OR column_default = '') "
                "  AND table_name = ANY($1::text[])",
                list(_SERIAL_AUDIT_TABLES),
            )
            broken_tables = [r["table_name"] for r in existing_rows]

            if not broken_tables:
                logger.debug(
                    "✅ FIX-SERIAL-AUDIT: كل أعمدة id سليمة "
                    f"({len(_SERIAL_AUDIT_TABLES)} جدول مفصول)")
                self._serial_audit_done = True
                return 0

            logger.warning(
                f"🚨 FIX-SERIAL-AUDIT: كُشف {len(broken_tables)} جدول "
                f"بلا DEFAULT على id: {broken_tables} — بدء الإصلاح..."
            )

            for table in broken_tables:
                if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", table):
                    logger.warning(
                        f"⚠️ FIX-SERIAL-AUDIT: اسم جدول غير صالح "
                        f"→ تخطي: {table!r}")
                    errors += 1
                    continue
                seq_name = f"{table}_id_seq"
                try:
                    await conn.execute(
                        f"CREATE SEQUENCE IF NOT EXISTS {seq_name}"
                    )
                    await conn.execute(
                        f"ALTER SEQUENCE {seq_name} "
                        f"OWNED BY {table}.id"
                    )
                    await conn.execute(
                        "ALTER TABLE {} "
                        "ALTER COLUMN id SET DEFAULT nextval('{}')".format(_validate_col(table), _validate_col(seq_name))
                    )
                    await conn.execute(
                        "SELECT setval('{}', "
                        "COALESCE((SELECT MAX(id) FROM {}), 0) + 1, "
                        f"false)".format(_validate_col(seq_name), _validate_col(table))
                    )
                    fixed += 1
                    logger.warning(
                        f"✅ FIX-SERIAL-AUDIT: استُعيد SERIAL على "
                        f"{table}.id (sequence={seq_name})"
                    )
                except Exception as _fe:
                    errors += 1
                    logger.error(
                        f"❌ FIX-SERIAL-AUDIT: فشل إصلاح {table}.id: "
                        f"{_fe}"
                    )

            if fixed:
                logger.warning(
                    f"🛡️ FIX-SERIAL-AUDIT: أُصلح {fixed} جدول "
                    f"كان بلا SERIAL ({errors} فشل, {skipped} تخطي)"
                )
                try:
                    _CONFLICT_TARGET_CACHE.clear()
                except Exception:
                    pass

            if fixed == len(broken_tables):
                self._serial_audit_done = True

            return fixed

        except Exception as e:
            logger.error(
                f"❌ FIX-SERIAL-AUDIT: فشل الفحص الشامل: {e}",
                exc_info=True,
            )
            return 0

    async def _upsert_setting(
        self, conn, key: str, value: str,
    ) -> bool:
        try:
            await self._execute_with_conn(
                conn,
                "INSERT INTO settings (key, value) "
                "VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET "
                "value = EXCLUDED.value",
                key, value)
            return True
        except Exception as e:
            logger.warning(f"⚠️ _upsert_setting({key}): {e}")
            return False

    async def _fetch_all_columns_map(
        self, conn, tables: List[str],
    ) -> Dict[str, Set[str]]:
        result: Dict[str, Set[str]] = {}
        if not tables:
            return result
        try:
            if USE_POSTGRES:
                for t in tables:
                    result[t] = set()
                rows = await conn.fetch(
                    "SELECT table_name, column_name "
                    "FROM information_schema.columns "
                    "WHERE table_schema = current_schema() "
                    "  AND table_name = ANY($1::text[])", tables)
                for r in rows:
                    result.setdefault(r["table_name"], set()).add(
                        r["column_name"])
            elif USE_MYSQL:
                for t in tables:
                    result[t] = set()
                cursor = await conn.cursor()
                try:
                    placeholders = ",".join(["%s"] * len(tables))
                    await cursor.execute(
                        "SELECT TABLE_NAME, COLUMN_NAME "
                        "FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = DATABASE() "
                        f"  AND TABLE_NAME IN ({placeholders})",
                        tables)
                    for r in await cursor.fetchall():
                        result.setdefault(r[0], set()).add(r[1])
                finally:
                    await cursor.close()
            else:
                for table in tables:
                    if not re.match(
                            r"^[a-zA-Z_][a-zA-Z0-9_]*$", table):
                        result[table] = set()
                        continue
                    try:
                        cur = await conn.execute(
                            "PRAGMA table_info({})".format(_validate_col(table)))
                        try:
                            rows = await cur.fetchall()
                            result[table] = {r[1] for r in rows}
                        finally:
                            try:
                                await cur.close()
                            except Exception:
                                pass
                    except Exception as te:
                        logger.warning(
                            f"⚠️ _fetch_all_columns_map SQLite "
                            f"({table}): {te}")
                        result[table] = set()
        except Exception as e:
            logger.warning(f"⚠️ _fetch_all_columns_map: {e}")
        return result

    def _find_mixin_method(self, name: str):
        for cls in type(self).__mro__:
            if cls is Database:
                continue
            if cls is object:
                break
            if name in cls.__dict__:
                return cls.__dict__[name]
        return None

    async def has_active_subscription(self, user_id: int) -> bool:
        if self._is_dev_user(user_id):
            return True
        cache_key = f"has_active_sub_{user_id}"
        cached = await internal_cache.get(cache_key)
        if cached is not None:
            return cached
        if USE_POSTGRES and self._mv_available:
            try:
                row = await self.fetchval(
                    "SELECT 1 FROM mv_active_user_limits "
                    "WHERE user_id = ? LIMIT 1", (user_id,))
                result = row is not None
                await internal_cache.set(
                    cache_key, result, ttl=SUB_CACHE_TTL)
                return result
            except Exception as e:
                logger.debug(
                    f"⚠️ MV lookup فشل، fallback للـ slow path: {e}")
        row = await self.fetchval(
            "SELECT 1 FROM subscriptions s "
            "JOIN plans p ON s.plan_id = p.id "
            "WHERE s.user_id = ? AND s.status = 'active' "
            "  AND s.end_date > ? "
            "  AND p.is_active = 1 "
            "LIMIT 1",
            (user_id, TimeUtils.utc_now()))
        result = row is not None
        await internal_cache.set(
            cache_key, result, ttl=SUB_CACHE_TTL)
        return result

    # ═════════════════════════════════════════════════════════════════
    # 🔴 v7.7.76 FIX-DB40: ضمان وجود صف users قبل اشتراك المطور
    # ═════════════════════════════════════════════════════════════════
    async def ensure_dev_subscription(self, user_id: int) -> bool:
        if not self._is_dev_user(user_id):
            return False
        try:
            async with await self._get_user_lock(user_id):
                async with self.transaction() as conn:
                    # 🆕 FIX-DB40: ضمان وجود صف users قبل الاشتراك
                    # لمنع ForeignKeyViolationError على
                    # subscriptions_user_id_fkey عند أول تشغيل
                    # على قاعدة بيانات جديدة (Aiven).
                    try:
                        _fk_now = TimeUtils.utc_now()
                        if USE_POSTGRES:
                            await self._execute_with_conn(
                                conn,
                                "INSERT INTO users "
                                "(user_id, username, first_name, "
                                " referral_code, trial_used, "
                                " created_at, updated_at) "
                                "VALUES ($1, $2, $3, $4, 0, $5, $6) "
                                "ON CONFLICT (user_id) DO NOTHING",
                                user_id, "developer", "Developer",
                                secrets.token_urlsafe(9),
                                _fk_now, _fk_now)
                        elif USE_MYSQL:
                            await self._execute_with_conn(
                                conn,
                                "INSERT IGNORE INTO users "
                                "(user_id, username, first_name, "
                                " referral_code, trial_used, "
                                " created_at, updated_at) "
                                "VALUES (%s, %s, %s, %s, 0, %s, %s)",
                                user_id, "developer", "Developer",
                                secrets.token_urlsafe(9),
                                _fk_now, _fk_now)
                        else:
                            await self._execute_with_conn(
                                conn,
                                "INSERT OR IGNORE INTO users "
                                "(user_id, username, first_name, "
                                " referral_code, trial_used, "
                                " created_at, updated_at) "
                                "VALUES (?, ?, ?, ?, 0, ?, ?)",
                                user_id, "developer", "Developer",
                                secrets.token_urlsafe(9),
                                TimeUtils.sql_iso(),
                                TimeUtils.sql_iso())
                        logger.info(
                            f"🆕 v7.7.76 FIX-DB40: صف users مضمون "
                            f"للمطور {user_id} (FK-safe)")
                    except Exception as _fk_e:
                        logger.warning(
                            f"⚠️ v7.7.76 FIX-DB40: فشل تأمين صف "
                            f"users للمطور {user_id}: {_fk_e} "
                            "— قد يفشل INSERT subscriptions")

                    sql_existing = (
                        "SELECT 1 FROM subscriptions "
                        "WHERE user_id = ? "
                        "AND provider = ? "
                        "AND status = 'active' "
                        "AND end_date > ? "
                        "LIMIT 1")
                    now_param = (
                        TimeUtils.utc_now() if USE_POSTGRES
                        else TimeUtils.sql_iso())
                    existing = await self._fetchval_with_conn(
                        conn, sql_existing,
                        user_id, self._DEV_PROVIDER, now_param)
                    if existing:
                        return True
                    plan_id = await self._fetchval_with_conn(
                        conn,
                        "SELECT id FROM plans WHERE is_active = 1 "
                        "ORDER BY price DESC LIMIT 1")
                    if not plan_id:
                        logger.warning(
                            f"⚠️ ensure_dev_subscription: لا توجد "
                            f"خطط نشطة — تعذّر منح اشتراك دائم "
                            f"للمستخدم {user_id}")
                        return False
                    far_future = (
                        TimeUtils.utc_now()
                        + timedelta(days=self._DEV_DURATION_DAYS))
                    if USE_POSTGRES:
                        await self._execute_with_conn(
                            conn,
                            "INSERT INTO subscriptions "
                            "(user_id, plan_id, status, start_date, "
                            " end_date, auto_renew, provider, "
                            " provider_subscription_id, "
                            " created_at, updated_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?)",
                            user_id, plan_id, 'active',
                            TimeUtils.utc_now(), far_future, 0,
                            self._DEV_PROVIDER, 'permanent',
                            TimeUtils.utc_now(), TimeUtils.utc_now())
                    else:
                        await self._execute_with_conn(
                            conn,
                            "INSERT INTO subscriptions "
                            "(user_id, plan_id, status, start_date, "
                            " end_date, auto_renew, provider, "
                            " provider_subscription_id, "
                            " created_at, updated_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?)",
                            user_id, plan_id, 'active',
                            TimeUtils.sql_iso(),
                            far_future.strftime('%Y-%m-%d %H:%M:%S'),
                            0, self._DEV_PROVIDER, 'permanent',
                            TimeUtils.sql_iso(), TimeUtils.sql_iso())
                    await self._refresh_user_subscription_end(
                        conn, user_id)
                    await user_cache.invalidate(user_id)
                    logger.info(
                        f"👑 اشتراك دائم أُنشئ للمطور {user_id} "
                        f"(plan={plan_id}, "
                        f"+{self._DEV_DURATION_DAYS} يوم)")
                    return True
        except Exception as e:
            logger.error(
                f"❌ ensure_dev_subscription({user_id}): {e}",
                exc_info=True)
            return False

    async def ensure_all_dev_subscriptions(self) -> int:
        dev_ids = self._get_dev_ids()
        if not dev_ids:
            logger.info(
                "ℹ️ ensure_all_dev_subscriptions: لا مطورين مُعرَّفين")
            return 0
        count = 0
        for dev_id in dev_ids:
            if await self.ensure_dev_subscription(dev_id):
                count += 1
            else:
                logger.warning(
                    f"⚠️ فشل تأمين اشتراك دائم للمطور {dev_id}")
        logger.info(
            f"👑 ensure_all_dev_subscriptions: "
            f"{count}/{len(dev_ids)} مطورين جاهزون")
        return count

    async def invalidate_subscription_cache(self, user_id: int):
        await self._invalidate_user_cache_keys(user_id)

    async def _refresh_user_subscription_end(
        self, conn, user_id: int,
    ) -> None:
        if USE_POSTGRES:
            end = await self._fetchval_with_conn(
                conn,
                "SELECT MAX(end_date) FROM subscriptions "
                "WHERE user_id = ? AND status = 'active' "
                "AND end_date > CURRENT_TIMESTAMP AT TIME ZONE 'UTC'",
                user_id)
        elif USE_MYSQL:
            end = await self._fetchval_with_conn(
                conn,
                "SELECT MAX(end_date) FROM subscriptions "
                "WHERE user_id = ? AND status = 'active' "
                "AND end_date > UTC_TIMESTAMP()",
                user_id)
        else:
            end = await self._fetchval_with_conn(
                conn,
                "SELECT MAX(end_date) FROM subscriptions "
                "WHERE user_id = ? AND status = 'active' "
                "AND end_date > datetime('now')",
                user_id)
        if USE_POSTGRES:
            await self._execute_with_conn(
                conn,
                "UPDATE users SET subscription_end = ?, "
                "updated_at = ? WHERE user_id = ?",
                end, TimeUtils.utc_now(), user_id)
        else:
            await self._execute_with_conn(
                conn,
                "UPDATE users SET subscription_end = ?, "
                "updated_at = ? WHERE user_id = ?",
                end, TimeUtils.sql_iso(), user_id)

    async def _do_bootstrap_inner(self, conn) -> bool:
        if USE_POSTGRES and not await self._pg_check_tx_alive(conn):
            logger.error(
                "❌ bootstrap استلم tx مُجهضة — إيقاف فوري")
            raise RuntimeError(
                "v7.7.71: bootstrap received aborted tx")

        tables_hash = self._compute_tables_hash()
        legacy_tables_hash = self._compute_legacy_tables_hash()

        try:
            has_settings = await _table_exists(conn, "settings")
        except Exception as _te:
            logger.debug(f"_table_exists(settings): {_te}")
            has_settings = True

        if has_settings:
            stored_tables_hash = await self._fetchval_with_conn(
                conn, _sql_get_setting_value(), "tables_hash")
        else:
            stored_tables_hash = None
            logger.info(
                "🆕 v7.7.71: جدول settings غير موجود — "
                "أول تشغيل، سيُنشأ عبر _create_tables")

        if stored_tables_hash == legacy_tables_hash:
            logger.info(
                "🔄 ترقية tables_hash من v7.7.28 → v7.7.29 "
                "(بلا إعادة إنشاء جداول)")
            ok = await self._upsert_setting(
                conn, "tables_hash", tables_hash)
            if not ok:
                raise RuntimeError(
                    "failed to persist the required tables_hash marker"
                )
            stored_tables_hash = tables_hash

        if stored_tables_hash != tables_hash:
            t_tables = time.monotonic()

            try:
                await self._create_tables()
                logger.info(
                    f"✅ create_tables (tx مستقلة) في "
                    f"{time.monotonic() - t_tables:.2f}s")
            except Exception as _ct_e:
                logger.error(
                    f"❌ _create_tables فشل: {_ct_e} — "
                    f"تحقّق من database_tables.py",
                    exc_info=True)
                raise RuntimeError(
                    "required core table creation failed"
                ) from _ct_e

            if USE_POSTGRES and not await self._pg_check_tx_alive(conn):
                logger.error(
                    "❌ tx الـ bootstrap أُجهضت بعد _create_tables — "
                    "سبب غير متوقّع (يجب أن تكون مستقلة). "
                    "إيقاف bootstrap بأمان."
                )
                raise RuntimeError(
                    "bootstrap tx aborted after _create_tables")

            try:
                async with self.connection() as _hconn:
                    await self._upsert_setting(
                        _hconn, "tables_hash", tables_hash)
                logger.info(
                    "✅ v7.7.72 FIX-DB25: tables_hash محفوظ مباشرة "
                    "بعد create_tables (tx مستقلة)")
            except Exception as _he:
                logger.warning(
                    f"⚠️ v7.7.72 FIX-DB25: فشل حفظ tables_hash "
                    f"المبكر: {_he} — سيُحاول في tx الأم")

            ok = await self._upsert_setting(
                conn, "tables_hash", tables_hash)
            if not ok:
                raise RuntimeError(
                    "failed to persist the required tables_hash marker"
                )
        else:
            logger.info("⏩ الجداول موجودة — تخطي create_tables")

        if USE_POSTGRES and not self._serial_audit_done:
            try:
                async with self.connection() as _ser_conn:
                    _fixed_count = await self._ensure_serial_columns_postgres(
                        _ser_conn
                    )
                    if _fixed_count:
                        logger.warning(
                            f"🛡️ v7.7.75 FIX-DB39: {_fixed_count} جدول "
                            f"أُصلح قبل bootstrap — id DEFAULT مضمون"
                        )
            except Exception as _ser_e:
                logger.warning(
                    f"⚠️ v7.7.75 FIX-DB39: فشل الفحص الدفاعي: "
                    f"{_ser_e} — متابعة bootstrap بأمان"
                )

        current_hash = self._compute_bootstrap_hash()
        stored_hash = await self._fetchval_with_conn(
            conn, _sql_get_setting_value(), "bootstrap_hash")
        if stored_hash == current_hash:
            logger.info("⏩ bootstrap محدّث — تخطي migrate")
        else:
            t_mig = time.monotonic()

            migration_ok, migration_error = await self._run_with_savepoint(
                conn, "sp_migrate_schema",
                self._migrate_schema, conn,
                on_fail="log",
            )
            if not migration_ok:
                logger.error(
                    "❌ schema migration failed; bootstrap_hash was not updated "
                    "and startup must stop so the migration can be retried: %s",
                    migration_error,
                )
                raise RuntimeError(
                    "required schema migration failed"
                ) from migration_error

            await self._run_with_savepoint(
                conn, "sp_init_default_data",
                self._init_default_data, conn,
                on_fail="log",
            )

            elapsed = time.monotonic() - t_mig
            ok = await self._upsert_setting(
                conn, "bootstrap_hash", current_hash)
            if not ok:
                raise RuntimeError(
                    "failed to persist the required bootstrap_hash marker"
                )
            logger.info(f"✅ ترحيل في {elapsed:.2f}s")

        try:
            secondary_indexes = self._get_secondary_indexes()
            if secondary_indexes:
                await self._create_secondary_indexes(secondary_indexes)
        except Exception as e:
            logger.warning(f"⚠️ _create_secondary_indexes: {e}")

        if USE_POSTGRES:
            await self._run_with_savepoint(
                conn, "sp_mv_init",
                self._ensure_materialized_views_postgres, conn,
                on_fail="log",
            )
            await self._run_with_savepoint(
                conn, "sp_tune_autovacuum",
                self._tune_heavy_tables_autovacuum, conn,
                on_fail="log",
            )

        await self._run_with_savepoint(
            conn, "sp_import_bw",
            self._import_banned_words, conn,
            on_fail="log",
        )
        await self._run_with_savepoint(
            conn, "sp_import_ar",
            self._import_auto_replies, conn,
            on_fail="log",
        )

        if USE_POSTGRES:
            try:
                await self._analyze_after_tune(conn)
            except Exception as e:
                logger.debug(f"analyze after tune: {e}")
        return True

    async def _bootstrap(
        self, *, with_background: bool = True,
    ) -> bool:
        async with self._bootstrap_lock:
            try:
                await self.initialize()
                self._in_bootstrap_tx = True
                try:
                    async with self.transaction() as conn:
                        bootstrap_ok = await self._do_bootstrap_inner(conn)
                        if not bootstrap_ok:
                            raise RuntimeError(
                                "database bootstrap returned an unsuccessful result"
                            )
                finally:
                    self._in_bootstrap_tx = False

                try:
                    if hasattr(self, "migrate_reminders_columns"):
                        await self.migrate_reminders_columns()
                        logger.info(
                            "✅ migrate_reminders_columns: تم")
                    else:
                        logger.debug(
                            "ℹ️ migrate_reminders_columns غير متاحة "
                            "(RemindersMixin لم يُحمَّل)")
                except Exception as _mrc_e:
                    logger.warning(
                        "⚠️ migrate_reminders_columns: %s", _mrc_e)

                if not self._dev_subscription_ensured:
                    try:
                        await self.ensure_all_dev_subscriptions()
                        self._dev_subscription_ensured = True
                    except Exception as e:
                        logger.warning(
                            f"⚠️ ensure_all_dev_subscriptions: {e}",
                            exc_info=True)

                if USE_POSTGRES and self._pending_secondary_indexes:
                    try:
                        pending = self._pending_secondary_indexes
                        self._pending_secondary_indexes = []
                        logger.info(
                            f"⏭️ تنفيذ {len(pending)} فهرس مؤجل "
                            f"بعد commit...")
                        await self._create_secondary_indexes(pending)
                    except Exception as e:
                        logger.warning(
                            f"⚠️ الفهارس المؤجلة: {e}")

                if USE_POSTGRES:
                    async def _run_maint_bg():
                        try:
                            from database_tables import (
                                _run_maintenance_postgres)
                            async with self._connection() as _vac_conn:
                                await _run_maintenance_postgres(
                                    _vac_conn, logger)
                            logger.info(
                                "✅ maintenance post-bootstrap اكتمل "
                                "(خلفية)")
                        except asyncio.CancelledError:
                            logger.debug(
                                "⏹️ maintenance post-bootstrap "
                                "cancelled")
                            raise
                        except Exception as _vac_e:
                            logger.debug(
                                f"⚠️ maintenance post-bootstrap "
                                f"(bg): {_vac_e}")

                    self._spawn_bg_task(_run_maint_bg())

                if with_background:
                    if CACHE_AVAILABLE and (
                        self._cache_cleanup_task is None
                        or self._cache_cleanup_task.done()
                    ):
                        self._cache_cleanup_task = (
                            asyncio.create_task(
                                cache_cleanup_task()))
                return True
            except Exception as e:
                logger.error(
                    f"❌ فشل التهيئة: {e}", exc_info=True)
                return False

    async def _migrate_penalty_defaults(self) -> None:
        """Apply the one-time legacy penalty defaults using the DB adapter."""
        if USE_MYSQL:
            key_col, value_col = "`key`", "`value`"
            # MySQL DDL implicitly commits an open transaction. Create the
            # marker table on a standalone connection before starting the
            # data migration transaction below.
            async with self.connection() as conn:
                await self._execute_with_conn(
                    conn,
                    "CREATE TABLE IF NOT EXISTS bootstrap_meta "
                    f"({key_col} VARCHAR(255) PRIMARY KEY, {value_col} TEXT)",
                )
        else:
            key_col, value_col = "key", "value"

        async with self.transaction() as conn:
            if not USE_MYSQL:
                # This marker table is absent from some legacy schemas.
                await self._execute_with_conn(
                    conn,
                    "CREATE TABLE IF NOT EXISTS bootstrap_meta "
                    f"({key_col} VARCHAR(255) PRIMARY KEY, {value_col} TEXT)",
                )

            already = await self._fetchval_with_conn(
                conn,
                f"SELECT {value_col} FROM bootstrap_meta WHERE {key_col} = ?",
                "penalty_migrated_v5776",
                default=None,
            )
            if already:
                logger.debug("v5.7.76 penalty migration: already done")
                return

            r1 = await self._execute_with_conn(
                conn,
                "UPDATE group_security SET auto_penalty = 'mute' "
                "WHERE auto_penalty = 'none' OR auto_penalty IS NULL",
            )
            r2 = await self._execute_with_conn(
                conn,
                "UPDATE group_security SET warn_penalty = 'mute' "
                "WHERE warn_penalty = 'ban'",
            )
            r3 = await self._execute_with_conn(
                conn,
                "UPDATE group_security SET delete_penalty = 'mute' "
                "WHERE delete_penalty = 'none' OR delete_penalty IS NULL",
            )

            if USE_MYSQL:
                upsert = (
                    "INSERT INTO bootstrap_meta "
                    f"({key_col}, {value_col}) VALUES (?, ?) "
                    f"ON DUPLICATE KEY UPDATE {value_col} = VALUES({value_col})"
                )
            else:
                upsert = (
                    "INSERT INTO bootstrap_meta "
                    f"({key_col}, {value_col}) VALUES (?, ?) "
                    f"ON CONFLICT ({key_col}) DO UPDATE "
                    f"SET {value_col} = excluded.{value_col}"
                )
            await self._execute_with_conn(
                conn, upsert, "penalty_migrated_v5776", "1"
            )
            logger.info(
                "🆕 v5.7.76 penalty migration: auto=%s warn=%s delete=%s",
                r1, r2, r3,
            )

    async def initialize_db(self) -> bool:
        result = await self._bootstrap(with_background=True)
        if not result:
            return False
        try:
            await self._migrate_penalty_defaults()
        except Exception as _pm_e:
            logger.error(
                "❌ v5.7.76 penalty migration failed; refusing to report "
                "database initialization as successful: %s",
                _pm_e,
                exc_info=True,
            )
            return False
        logger.info("✅ تم تهيئة DB")
        return True

    pre_initialize = initialize_db

    async def get_start_data(self, user_id: int) -> Optional[Dict]:
        cache_key = f"start_data_{user_id}"
        cached = await internal_cache.get(cache_key)
        if cached is not None:
            return _clone_start_data(cached)
        try:
            row = await self.fetchone(
                """
                SELECT u.user_id, u.username, u.first_name, u.language,
                       u.auto_publish, u.auto_recycle, u.banned,
                       u.trial_used, u.active_channel,
                       (SELECT 1 FROM subscriptions s
                        JOIN plans p ON s.plan_id = p.id
                        WHERE s.user_id = u.user_id
                          AND s.status = 'active'
                          AND s.end_date > ?
                          AND p.is_active = 1
                        LIMIT 1) AS has_sub,
                       (SELECT COUNT(*) FROM user_channels uc
                        WHERE uc.user_id = u.user_id
                          AND uc.banned = 0
                       ) AS channels_count,
                       (SELECT COUNT(*) FROM user_groups_link g
                        WHERE g.user_id = u.user_id
                       ) AS groups_count,
                       (SELECT COUNT(*) FROM posts p
                        WHERE p.channel_db_id =
                              COALESCE(u.active_channel, -1)
                          AND p.published = 0
                       ) AS unpublished_posts,
                       (SELECT COUNT(*) FROM posts p
                        JOIN user_channels uc2
                          ON p.channel_db_id = uc2.id
                        WHERE uc2.user_id = u.user_id
                          AND p.published = 0
                       ) AS total_unpublished_posts
                FROM users u
                WHERE u.user_id = ?
                """,
                (TimeUtils.utc_now(), user_id))
        except Exception as e:
            logger.error(f"❌ get_start_data: {e}", exc_info=True)
            return None
        if not row:
            return None
        data = dict(row)
        data["has_subscription"] = (
            data.pop("has_sub", None) is not None)
        if not data["has_subscription"] and self._is_dev_user(user_id):
            data["has_subscription"] = True
        data["channels_count"] = data.get("channels_count") or 0
        data["groups_count"] = data.get("groups_count") or 0
        data["unpublished_posts"] = (
            data.get("unpublished_posts") or 0)
        data["total_unpublished_posts"] = (
            data.get("total_unpublished_posts") or 0)
        if data.get("active_channel"):
            try:
                ch = await self.fetchone(
                    "SELECT id, channel_name, channel_id "
                    "FROM user_channels "
                    "WHERE id = ? AND user_id = ? AND banned = 0",
                    (data["active_channel"], user_id))
                if ch:
                    data["channel_info"] = {
                        "id": ch.get("id"),
                        "channel_name": ch.get("channel_name"),
                        "channel_id": ch.get("channel_id"),
                    }
                    data["channel_name"] = ch.get("channel_name")
                    data["channel_id"] = ch.get("channel_id")
                else:
                    data["channel_info"] = None
            except Exception:
                data["channel_info"] = None
        else:
            data["channel_info"] = None
        await internal_cache.set(
            cache_key, _clone_start_data(data), ttl=USER_CACHE_TTL)
        return data

    async def get_user_full_data(
        self, user_id: int, include_stats: bool = True,
    ) -> Optional[Dict]:
        try:
            if include_stats:
                row = await self.fetchone(
                    """
                    SELECT u.user_id, u.username, u.first_name,
                           u.language, u.auto_publish, u.auto_recycle,
                           u.banned, u.trial_used, u.subscription_end,
                           u.active_channel,
                           (SELECT 1 FROM subscriptions s
                            JOIN plans p ON s.plan_id = p.id
                            WHERE s.user_id = u.user_id
                              AND s.status = 'active'
                              AND s.end_date > ?
                              AND p.is_active = 1
                            LIMIT 1) AS has_sub,
                           (SELECT COUNT(*) FROM user_channels uc
                            WHERE uc.user_id = u.user_id
                              AND uc.banned = 0
                           ) AS channels_count,
                           (SELECT COUNT(*) FROM user_groups_link g
                            WHERE g.user_id = u.user_id
                           ) AS groups_count,
                           (SELECT COUNT(*) FROM posts p
                            WHERE p.channel_db_id =
                                  COALESCE(u.active_channel, -1)
                              AND p.published = 0
                           ) AS unpublished_posts,
                           (SELECT COUNT(*) FROM posts p
                            JOIN user_channels uc2
                              ON p.channel_db_id = uc2.id
                            WHERE uc2.user_id = u.user_id
                              AND p.published = 0
                           ) AS total_unpublished_posts
                    FROM users u
                    WHERE u.user_id = ?
                    """,
                    (TimeUtils.utc_now(), user_id))
            else:
                row = await self.fetchone(
                    "SELECT user_id, username, first_name, language, "
                    "auto_publish, auto_recycle, banned, trial_used, "
                    "subscription_end, active_channel "
                    "FROM users WHERE user_id = ?", (user_id,))
        except Exception as e:
            logger.error(f"❌ get_user_full_data: {e}")
            return None
        if not row:
            return None
        result = dict(row)
        if include_stats:
            result["has_subscription"] = (
                result.pop("has_sub", None) is not None)
            if not result["has_subscription"] and self._is_dev_user(user_id):
                result["has_subscription"] = True
            result["channels_count"] = (
                result.get("channels_count") or 0)
            result["groups_count"] = (
                result.get("groups_count") or 0)
            result["unpublished_posts"] = (
                result.get("unpublished_posts") or 0)
            result["total_unpublished_posts"] = (
                result.get("total_unpublished_posts") or 0)
        else:
            result["has_subscription"] = False
            result["unpublished_posts"] = 0
            result["total_unpublished_posts"] = 0
            result["channels_count"] = 0
            result["groups_count"] = 0
        if result.get("active_channel"):
            try:
                ch = await self.fetchone(
                    "SELECT id, channel_name, channel_id, banned "
                    "FROM user_channels WHERE id = ? AND user_id = ?",
                    (result["active_channel"], user_id))
                if ch and not ch.get("banned", 0):
                    result["channel_id"] = ch.get("channel_id")
                    result["channel_db_id"] = ch.get("id")
                    result["channel_name"] = ch.get("channel_name")
                    result["channel_banned"] = 0
                    result["channel_info"] = {
                        "id": ch.get("id"),
                        "channel_name": ch.get("channel_name"),
                        "channel_id": ch.get("channel_id"),
                        "banned": 0,
                    }
                else:
                    result["channel_info"] = None
            except Exception:
                result["channel_info"] = None
        else:
            result["channel_info"] = None
        return result

    async def get_user(
        self, user_id: int, include_stats: bool = False,
    ) -> Optional[Dict]:
        try:
            if CACHE_AVAILABLE:
                cached_data = await user_cache.get(user_id)
                if cached_data:
                    user_data = cached_data.get("user_data")
                    if user_data:
                        user_data = _clone_start_data(user_data)
                        if include_stats:
                            user_data["unpublished_posts"] = (
                                cached_data.get(
                                    "unpublished_posts", 0))
                            user_data["total_unpublished_posts"] = (
                                cached_data.get(
                                    "total_unpublished_posts", 0))
                            user_data["has_subscription"] = (
                                cached_data.get(
                                    "has_subscription", False))
                            if (not user_data["has_subscription"]
                                    and self._is_dev_user(user_id)):
                                user_data["has_subscription"] = True
                            user_data["channels_count"] = (
                                cached_data.get("channels_count", 0))
                            user_data["groups_count"] = (
                                cached_data.get("groups_count", 0))
                        else:
                            user_data["has_subscription"] = False
                            user_data["channels_count"] = 0
                            user_data["groups_count"] = 0
                            user_data["unpublished_posts"] = 0
                            user_data["total_unpublished_posts"] = 0
                        return user_data
            cached = await internal_cache.get(
                f"user_{user_id}_{include_stats}")
            if cached:
                return _clone_start_data(cached)
            if include_stats:
                row = await self.fetchone(
                    """
                    SELECT u.user_id, u.username, u.first_name,
                           u.language, u.auto_publish, u.auto_recycle,
                           u.banned, u.trial_used, u.subscription_end,
                           u.active_channel,
                           (SELECT 1 FROM subscriptions s
                            JOIN plans p ON s.plan_id = p.id
                            WHERE s.user_id = u.user_id
                              AND s.status = 'active'
                              AND s.end_date > ?
                              AND p.is_active = 1
                            LIMIT 1) AS has_sub,
                           (SELECT COUNT(*) FROM user_channels uc
                            WHERE uc.user_id = u.user_id
                              AND uc.banned = 0
                           ) AS channels_count,
                           (SELECT COUNT(*) FROM user_groups_link g
                            WHERE g.user_id = u.user_id
                           ) AS groups_count,
                           (SELECT COUNT(*) FROM posts p
                            WHERE p.channel_db_id =
                                  COALESCE(u.active_channel, -1)
                              AND p.published = 0
                           ) AS unpublished_posts,
                           (SELECT COUNT(*) FROM posts p
                            JOIN user_channels uc2
                              ON p.channel_db_id = uc2.id
                            WHERE uc2.user_id = u.user_id
                              AND p.published = 0
                           ) AS total_unpublished_posts
                    FROM users u
                    WHERE u.user_id = ?
                    """,
                    (TimeUtils.utc_now(), user_id))
            else:
                row = await self.fetchone(
                    "SELECT user_id, username, first_name, language, "
                    "auto_publish, auto_recycle, banned, trial_used, "
                    "subscription_end, active_channel "
                    "FROM users WHERE user_id = ?", (user_id,))
            if not row:
                return None
            data = dict(row)
            if include_stats:
                data["has_subscription"] = (
                    data.pop("has_sub", None) is not None)
                if (not data["has_subscription"]
                        and self._is_dev_user(user_id)):
                    data["has_subscription"] = True
                data["channels_count"] = (
                    data.get("channels_count") or 0)
                data["groups_count"] = (
                    data.get("groups_count") or 0)
                data["unpublished_posts"] = (
                    data.get("unpublished_posts") or 0)
                data["total_unpublished_posts"] = (
                    data.get("total_unpublished_posts") or 0)
            else:
                data["has_subscription"] = False
                data["channels_count"] = 0
                data["groups_count"] = 0
                data["unpublished_posts"] = 0
                data["total_unpublished_posts"] = 0
            if data.get("active_channel"):
                try:
                    ch = await self.fetchone(
                        "SELECT id, channel_name, channel_id, banned "
                        "FROM user_channels "
                        "WHERE id = ? AND user_id = ?",
                        (data["active_channel"], user_id))
                    if ch and not ch.get("banned", 0):
                        data["channel_id"] = ch.get("channel_id")
                        data["channel_db_id"] = ch.get("id")
                        data["channel_name"] = ch.get("channel_name")
                        data["channel_banned"] = 0
                    else:
                        data["channel_id"] = None
                        data["channel_name"] = None
                        data["channel_banned"] = 0
                except Exception:
                    data["channel_id"] = None
                    data["channel_name"] = None
                    data["channel_banned"] = 0
            else:
                data["channel_id"] = None
                data["channel_name"] = None
                data["channel_banned"] = 0
            await internal_cache.set(
                f"user_{user_id}_{include_stats}",
                _clone_start_data(data),
                ttl=USER_CACHE_TTL)
            if CACHE_AVAILABLE and include_stats:
                full_data = {
                    "user_data": _clone_start_data(data),
                    "language": data.get("language", "ar"),
                    "active_channel": data.get("active_channel"),
                    "channel_info": (
                        {
                            "id": data.get("channel_db_id"),
                            "channel_name": data.get("channel_name"),
                            "channel_id": data.get("channel_id"),
                            "banned": data.get(
                                "channel_banned", 0),
                        } if data.get("channel_id") else None),
                    "unpublished_posts": data.get(
                        "unpublished_posts", 0),
                    "total_unpublished_posts": data.get(
                        "total_unpublished_posts", 0),
                    "has_subscription": data.get(
                        "has_subscription", False),
                    "auto_publish": data.get("auto_publish", True),
                    "auto_recycle": data.get("auto_recycle", True),
                    "groups_count": data.get("groups_count", 0),
                    "channels_count": data.get("channels_count", 0),
                }
                await user_cache.set(user_id, full_data)
            return data
        except Exception as e:
            logger.error(f"❌ get_user: {e}", exc_info=True)
            return None

    async def _invalidate_user_cache_keys(self, user_id: int) -> None:
        for k in (
            f"user_{user_id}",
            f"user_{user_id}_True",
            f"user_{user_id}_False",
            f"lang_{user_id}",
            f"start_data_{user_id}",
            f"user_settings_batch_{user_id}",
            f"auto_publish_{user_id}",
            f"auto_recycle_{user_id}",
            f"has_active_sub_{user_id}",
            f"has_active_subscription_{user_id}",
            f"subscription_active_{user_id}",
            f"subscription_{user_id}",
        ):
            await internal_cache.invalidate(k)
        try:
            async with _USER_EXISTS_CACHE_LOCK:
                _USER_EXISTS_CACHE.pop(user_id, None)
        except Exception:
            pass
        if CACHE_AVAILABLE:
            try:
                await invalidate_user_cache(user_id)
            except Exception:
                pass

    async def register_user(
        self,
        user_id: int,
        username: str = "",
        first_name: str = "",
        force: bool = False,
    ) -> bool:
        invalidate_needed = False
        try:
            async with await self._get_user_lock(user_id):
                if not force:
                    exists = await self.fetchval(
                        "SELECT 1 FROM users WHERE user_id = ?",
                        (user_id,))
                    if exists:
                        cur = await self.fetchone(
                            "SELECT username, first_name "
                            "FROM users WHERE user_id = ?",
                            (user_id,))
                        cur_username = (
                            (cur or {}).get("username") or "")
                        cur_first = (
                            (cur or {}).get("first_name") or "")
                        need_update = False
                        if username and username != cur_username:
                            need_update = True
                        if first_name and \
                           first_name != cur_first:
                            need_update = True
                        if need_update:
                            uname_param = (
                                username if username else None)
                            fname_param = (
                                first_name if first_name else None)
                            await self.execute(
                                "UPDATE users SET "
                                "username = COALESCE(?, username), "
                                "first_name = COALESCE(?, first_name), "
                                "updated_at = ? "
                                "WHERE user_id = ?",
                                uname_param, fname_param,
                                TimeUtils.utc_now(), user_id)
                            invalidate_needed = True
                        if invalidate_needed:
                            try:
                                await self._invalidate_user_cache_keys(
                                    user_id)
                            except Exception:
                                pass
                        try:
                            async with _USER_EXISTS_CACHE_LOCK:
                                _USER_EXISTS_CACHE[user_id] = \
                                    time.monotonic()
                        except Exception:
                            pass
                        return True
                referral_code = secrets.token_urlsafe(9)
                now = TimeUtils.utc_now()
                if USE_POSTGRES:
                    async with self.transaction() as conn:
                        await self._execute_with_conn(
                            conn,
                            """INSERT INTO users
                               (user_id, username, first_name,
                                referral_code, trial_used,
                                created_at, updated_at)
                               VALUES ($1, $2, $3, $4, 0, $5, $6)
                               ON CONFLICT (user_id) DO UPDATE SET
                                   username = CASE
                                       WHEN EXCLUDED.username != ''
                                       THEN EXCLUDED.username
                                       ELSE users.username END,
                                   first_name = CASE
                                       WHEN EXCLUDED.first_name != ''
                                       THEN EXCLUDED.first_name
                                       ELSE users.first_name END,
                                   updated_at = EXCLUDED.updated_at""",
                            user_id, username, first_name,
                            referral_code, now, now)
                        await self._execute_with_conn(
                            conn,
                            "INSERT INTO user_points "
                            "(user_id, points, last_updated) "
                            "VALUES ($1, 0, $2) "
                            "ON CONFLICT (user_id) DO NOTHING",
                            user_id, now)
                        await self._execute_with_conn(
                            conn,
                            "INSERT INTO referral_rewards "
                            "(user_id, referral_count, "
                            "total_reward_days, "
                            "claimed_reward_days, "
                            "last_referral_date) "
                            "VALUES ($1, 0, 0, 0, NULL) "
                            "ON CONFLICT (user_id) DO NOTHING",
                            user_id)
                elif USE_MYSQL:
                    async with self.transaction() as conn:
                        await self._execute_with_conn(
                            conn,
                            """INSERT INTO users
                               (user_id, username, first_name,
                                referral_code, trial_used,
                                created_at, updated_at)
                               VALUES (%s, %s, %s, %s, 0, %s, %s)
                               ON DUPLICATE KEY UPDATE
                                   username = CASE
                                       WHEN VALUES(username) != ''
                                       THEN VALUES(username)
                                       ELSE users.username END,
                                   first_name = CASE
                                       WHEN VALUES(first_name) != ''
                                       THEN VALUES(first_name)
                                       ELSE users.first_name END,
                                   updated_at = VALUES(updated_at)""",
                            user_id, username, first_name,
                            referral_code, now, now)
                        await self._execute_with_conn(
                            conn,
                            "INSERT IGNORE INTO user_points "
                            "(user_id, points, last_updated) "
                            "VALUES (%s, 0, %s)", user_id, now)
                        await self._execute_with_conn(
                            conn,
                            "INSERT IGNORE INTO referral_rewards "
                            "(user_id, referral_count, "
                            "total_reward_days, "
                            "claimed_reward_days, "
                            "last_referral_date) "
                            "VALUES (%s, 0, 0, 0, NULL)", user_id)
                else:
                    async with self.transaction() as conn:
                        await self._execute_with_conn(
                            conn,
                            """INSERT INTO users
                               (user_id, username, first_name,
                                referral_code, trial_used,
                                created_at, updated_at)
                               VALUES (?, ?, ?, ?, 0, ?, ?)
                               ON CONFLICT(user_id) DO UPDATE SET
                                   username = CASE
                                       WHEN excluded.username != ''
                                       THEN excluded.username
                                       ELSE users.username END,
                                   first_name = CASE
                                       WHEN excluded.first_name != ''
                                       THEN excluded.first_name
                                       ELSE users.first_name END,
                                   updated_at = excluded.updated_at""",
                            user_id, username, first_name,
                            referral_code, now, now)
                        await self._execute_with_conn(
                            conn,
                            "INSERT OR IGNORE INTO user_points "
                            "(user_id, points, last_updated) "
                            "VALUES (?, 0, ?)", user_id, now)
                        await self._execute_with_conn(
                            conn,
                            "INSERT OR IGNORE INTO "
                            "referral_rewards "
                            "(user_id, referral_count, "
                            "total_reward_days, "
                            "claimed_reward_days, "
                            "last_referral_date) "
                            "VALUES (?, 0, 0, 0, NULL)", user_id)
            try:
                await self._invalidate_user_cache_keys(user_id)
            except Exception:
                pass
            try:
                async with _USER_EXISTS_CACHE_LOCK:
                    _USER_EXISTS_CACHE[user_id] = time.monotonic()
            except Exception:
                pass
            return True
        except Exception as e:
            logger.error(f"❌ register_user: {e}", exc_info=True)
            return False

    async def get_user_language(self, user_id: int) -> str:
        try:
            if CACHE_AVAILABLE:
                cached_data = await user_cache.get(user_id)
                if cached_data:
                    return cached_data.get("language") or "ar"
            cached_lang = await internal_cache.get(f"lang_{user_id}")
            if cached_lang:
                return cached_lang
            result = await self.fetchval(
                "SELECT language FROM users WHERE user_id = ?",
                (user_id,), default="ar")
            lang = result if result else "ar"
            await internal_cache.set(
                f"lang_{user_id}", lang, ttl=LANG_CACHE_TTL)
            return lang
        except Exception:
            return "ar"

    async def set_user_language(
        self, user_id: int, lang: str,
    ) -> bool:
        result = await self.execute(
            "UPDATE users SET language = ? WHERE user_id = ?",
            (lang, user_id)) > 0
        if result:
            await self._invalidate_user_cache_keys(user_id)
        return result

    async def get_auto_publish_status(self, user_id: int) -> bool:
        cache_key = f"auto_publish_{user_id}"
        cached = await internal_cache.get(cache_key)
        if cached is not None:
            return cached
        result = await self.fetchval(
            "SELECT auto_publish FROM users WHERE user_id = ?",
            (user_id,), default=1)
        is_enabled = result == 1
        await internal_cache.set(
            cache_key, is_enabled, ttl=SETTINGS_BATCH_CACHE_TTL)
        return is_enabled

    async def set_auto_publish(
        self, user_id: int, status: bool,
    ) -> bool:
        async with self.transaction() as conn:
            exists = await self._fetchval_with_conn(
                conn,
                "SELECT 1 FROM users WHERE user_id = ?", user_id)
            if not exists:
                return False
            await self._execute_with_conn(
                conn,
                "UPDATE users SET auto_publish = ? WHERE user_id = ?",
                1 if status else 0, user_id)
        await self._invalidate_user_cache_keys(user_id)
        return True

    async def get_auto_recycle_status(self, user_id: int) -> bool:
        cache_key = f"auto_recycle_{user_id}"
        cached = await internal_cache.get(cache_key)
        if cached is not None:
            return cached
        result = await self.fetchval(
            "SELECT auto_recycle FROM users WHERE user_id = ?",
            (user_id,), default=1)
        is_enabled = result == 1
        await internal_cache.set(
            cache_key, is_enabled, ttl=SETTINGS_BATCH_CACHE_TTL)
        return is_enabled

    async def set_auto_recycle(
        self, user_id: int, status: bool,
    ) -> bool:
        async with self.transaction() as conn:
            exists = await self._fetchval_with_conn(
                conn,
                "SELECT 1 FROM users WHERE user_id = ?", user_id)
            if not exists:
                return False
            await self._execute_with_conn(
                conn,
                "UPDATE users SET auto_recycle = ? WHERE user_id = ?",
                1 if status else 0, user_id)
        await self._invalidate_user_cache_keys(user_id)
        return True

    async def get_user_settings_batch(
        self, user_id: int,
    ) -> Dict[str, Any]:
        cache_key = f"user_settings_batch_{user_id}"
        cached = await internal_cache.get(cache_key)
        if cached is not None:
            return _clone_start_data(cached)
        row = await self.fetchone(
            "SELECT auto_publish, auto_recycle, language "
            "FROM users WHERE user_id = ?", (user_id,))
        if not row:
            data = {
                'auto_publish': True,
                'auto_recycle': True,
                'language': 'ar',
            }
        else:
            data = {
                'auto_publish': row.get('auto_publish', 1) == 1,
                'auto_recycle': row.get('auto_recycle', 1) == 1,
                'language': row.get('language') or 'ar',
            }
        await internal_cache.set(
            cache_key, data, ttl=SETTINGS_BATCH_CACHE_TTL)
        return _clone_start_data(data)

    async def is_user_banned(self, user_id: int) -> bool:
        result = await self.fetchval(
            "SELECT banned FROM users WHERE user_id = ?",
            (user_id,), default=0)
        return result == 1

    async def ban_user(self, user_id: int) -> bool:
        async with self.transaction() as conn:
            exists = await self._fetchval_with_conn(
                conn,
                "SELECT 1 FROM users WHERE user_id = ?", user_id)
            if not exists:
                return False
            await self._execute_with_conn(
                conn,
                "UPDATE users SET banned = 1 WHERE user_id = ?",
                user_id)
        await self._invalidate_user_cache_keys(user_id)
        return True

    async def unban_user(self, user_id: int) -> bool:
        async with self.transaction() as conn:
            exists = await self._fetchval_with_conn(
                conn,
                "SELECT 1 FROM users WHERE user_id = ?", user_id)
            if not exists:
                return False
            await self._execute_with_conn(
                conn,
                "UPDATE users SET banned = 0 WHERE user_id = ?",
                user_id)
        await self._invalidate_user_cache_keys(user_id)
        return True

    async def get_all_users(
        self, limit: int = 10000, offset: int = 0,
    ) -> List[Dict]:
        return await self.fetchall(
            "SELECT user_id, banned FROM users "
            "ORDER BY user_id LIMIT ? OFFSET ?",
            (limit, offset))

    async def iter_all_users(
        self, batch_size: int = 1000,
    ) -> AsyncGenerator[Dict, None]:
        last_user_id = 0
        while True:
            batch = await self.fetchall(
                "SELECT user_id, banned FROM users "
                "WHERE user_id > ? "
                "ORDER BY user_id LIMIT ?",
                (last_user_id, batch_size))
            if not batch:
                break
            for user in batch:
                yield user
            last_user_id = batch[-1]["user_id"]
            if len(batch) < batch_size:
                break

    async def mark_users_as_blocked(
        self, user_ids: List[int],
    ) -> int:
        if not user_ids:
            return 0
        try:
            total_updated = 0
            async with self.transaction() as conn:
                BATCH = 400 if DB_TYPE == "sqlite" else 500
                for i in range(0, len(user_ids), BATCH):
                    batch = user_ids[i: i + BATCH]
                    placeholders = ",".join(["?"] * len(batch))
                    if USE_MYSQL:
                        existing_count = await self._fetchval_with_conn(
                            conn,
                            "SELECT COUNT(*) FROM users "
                            "WHERE user_id IN ({})".format(placeholders),
                            *batch, default=0) or 0
                        await self._execute_with_conn(
                            conn,
                            "UPDATE users SET banned = 1 "
                            "WHERE user_id IN ({})".format(placeholders),
                            *batch)
                        total_updated += existing_count
                    else:
                        updated = await self._execute_with_conn(
                            conn,
                            "UPDATE users SET banned = 1 "
                            "WHERE user_id IN ({})".format(placeholders),
                            *batch)
                        total_updated += updated
            for uid in user_ids:
                try:
                    await self._invalidate_user_cache_keys(uid)
                except Exception:
                    pass
            return total_updated
        except Exception as e:
            logger.error(
                f"❌ mark_users_as_blocked: {e}", exc_info=True)
            return 0

    async def get_schedule(self, channel_db_id: int) -> Dict:
        async with self.transaction() as conn:
            await self._execute_with_conn(
                conn,
                "INSERT OR IGNORE INTO schedule "
                "(channel_db_id, schedule_type, interval_minutes) "
                "VALUES (?, 'interval_minutes', ?)",
                channel_db_id, DEFAULT_PUBLISH_INTERVAL_MINUTES)
            schedule = await self._fetchone_with_conn(
                conn,
                "SELECT * FROM schedule WHERE channel_db_id = ?",
                channel_db_id)
        return schedule if schedule else {}

    async def update_schedule(
        self, channel_db_id: int, **kwargs,
    ) -> bool:
        if not kwargs:
            return False
        allowed_columns = {
            "schedule_type", "interval_minutes", "interval_hours",
            "interval_days", "days_of_week", "specific_dates",
            "publish_time", "cron_expression", "next_publish_date",
        }
        for key in kwargs:
            if key not in allowed_columns:
                logger.error(f"❌ عمود غير صالح: {key}")
                return False
        exists = await self.fetchval(
            "SELECT 1 FROM schedule WHERE channel_db_id = ?",
            (channel_db_id,))
        if not exists:
            try:
                await self.execute(
                    "INSERT OR IGNORE INTO schedule "
                    "(channel_db_id, schedule_type, interval_minutes) "
                    "VALUES (?, 'interval_minutes', ?)",
                    (channel_db_id,
                     DEFAULT_PUBLISH_INTERVAL_MINUTES))
            except Exception as e:
                logger.warning(
                    f"⚠️ update_schedule auto-insert فشل: {e}")
        updates = [f"{key} = ?" for key in kwargs]
        values = list(kwargs.values()) + [channel_db_id]
        query = (
            "UPDATE schedule SET {} "
            "WHERE channel_db_id = ?".format(', '.join(updates)))
        try:
            await self.execute(query, tuple(values))
            try:
                await internal_cache.invalidate(
                    f"schedule_{channel_db_id}")
            except Exception:
                pass
            return True
        except Exception as e:
            logger.error(f"❌ update_schedule فشل: {e}")
            return False

    async def update_next_publish(self, channel_db_id: int) -> bool:
        async with self.transaction() as conn:
            schedule = await self._fetchone_with_conn(
                conn,
                "SELECT * FROM schedule WHERE channel_db_id = ?",
                channel_db_id)
            if not schedule:
                await self._execute_with_conn(
                    conn,
                    "INSERT OR IGNORE INTO schedule "
                    "(channel_db_id, schedule_type, "
                    "interval_minutes) "
                    "VALUES (?, 'interval_minutes', ?)",
                    channel_db_id, DEFAULT_PUBLISH_INTERVAL_MINUTES)
                schedule = await self._fetchone_with_conn(
                    conn,
                    "SELECT * FROM schedule "
                    "WHERE channel_db_id = ?", channel_db_id)
            last_publish = await self._fetchval_with_conn(
                conn,
                "SELECT last_publish_time FROM last_publish "
                "WHERE channel_db_id = ?", channel_db_id)
            last_time = TimeUtils.safe_parse_iso(last_publish)
            if last_time is None:
                last_time = TimeUtils.utc_now()
            schedule_type = schedule.get(
                "schedule_type", "interval_minutes")

            if schedule_type == "specific_dates":
                # The UI's sched_time option is a daily wall-clock time.
                # Convert it from the app's Mecca timezone to stored UTC.
                next_date = _compute_next_daily_publish_utc(
                    schedule.get("publish_time"),
                    now_utc=TimeUtils.utc_now(),
                    last_publish_utc=last_time,
                )
            else:
                try:
                    global_interval_str = await self._fetchval_with_conn(
                        conn, _sql_get_setting_value(),
                        "min_publish_interval")
                    global_interval = (
                        int(global_interval_str)
                        if global_interval_str else 0)
                except Exception:
                    global_interval = 0
                if schedule_type == "interval_minutes":
                    sched_mins = schedule.get("interval_minutes") or 0
                    try:
                        sched_mins = int(sched_mins)
                    except (ValueError, TypeError):
                        sched_mins = 0
                    if (sched_mins
                            and sched_mins != DEFAULT_PUBLISH_INTERVAL_MINUTES):
                        interval_minutes = max(1, sched_mins)
                    elif global_interval > 0:
                        interval_minutes = max(1, global_interval)
                    else:
                        interval_minutes = DEFAULT_PUBLISH_INTERVAL_MINUTES
                    interval_seconds = interval_minutes * 60
                elif schedule_type == "interval_hours":
                    interval_seconds = max(
                        1, schedule.get("interval_hours", 1)) * 3600
                elif schedule_type == "interval_days":
                    interval_seconds = max(
                        1, schedule.get("interval_days", 1)) * 86400
                else:
                    if global_interval > 0:
                        interval_seconds = global_interval * 60
                    else:
                        interval_seconds = (
                            DEFAULT_PUBLISH_INTERVAL_MINUTES * 60)
                compensated_seconds = max(
                    60,
                    interval_seconds - PUBLISH_POLLING_COMPENSATION_SECONDS)
                next_date = last_time + timedelta(
                    seconds=compensated_seconds)
                now = TimeUtils.utc_now()
                if next_date <= now:
                    delta = now - last_time
                    intervals_needed = (
                        int(delta.total_seconds() // compensated_seconds) + 1)
                    next_date = last_time + timedelta(
                        seconds=compensated_seconds * intervals_needed)

            await self._execute_with_conn(
                conn,
                "UPDATE schedule SET next_publish_date = ? "
                "WHERE channel_db_id = ?",
                next_date, channel_db_id)
        try:
            await internal_cache.invalidate(
                f"schedule_{channel_db_id}")
        except Exception:
            pass
        return True

    def _compute_publish_interval(
        self, row: Optional[Dict],
    ) -> int:
        if not row:
            return (
                DEFAULT_PUBLISH_INTERVAL_MINUTES * 60
                - PUBLISH_POLLING_COMPENSATION_SECONDS)
        st = row.get("schedule_type") or "interval_minutes"
        if st == "interval_minutes":
            im = row.get("interval_minutes") or 0
            try:
                im = int(im)
            except (ValueError, TypeError):
                im = 0
            if im and im != DEFAULT_PUBLISH_INTERVAL_MINUTES:
                mins = max(1, im)
            else:
                try:
                    gi = int(row.get("gi") or 0)
                except (ValueError, TypeError):
                    gi = 0
                mins = (max(1, gi) if gi > 0
                        else DEFAULT_PUBLISH_INTERVAL_MINUTES)
            return max(
                60,
                mins * 60 - PUBLISH_POLLING_COMPENSATION_SECONDS)
        if st == "interval_hours":
            return max(
                60,
                (row.get("interval_hours") or 1) * 3600
                - PUBLISH_POLLING_COMPENSATION_SECONDS)
        if st == "interval_days":
            return max(
                60,
                (row.get("interval_days") or 1) * 86400
                - PUBLISH_POLLING_COMPENSATION_SECONDS)
        try:
            gi = int(row.get("gi") or 0)
        except (ValueError, TypeError):
            gi = 0
        mins = (max(1, gi) if gi > 0
                else DEFAULT_PUBLISH_INTERVAL_MINUTES)
        return max(
            60,
            mins * 60 - PUBLISH_POLLING_COMPENSATION_SECONDS)

    async def mark_published_and_advance(
        self, channel_db_id: int, post_id: int, *,
        claim_version: int | None = None,
        raise_on_error: bool = False,
    ) -> bool:
        if post_id is None or channel_db_id is None:
            return False
        now = TimeUtils.utc_now()
        # Read the global interval outside the write transaction. A missing or
        # temporarily unavailable settings table must not abort the PostgreSQL
        # transaction that confirms an already-delivered Telegram post.
        try:
            gi_raw = await self.fetchval(
                _sql_get_setting_value(),
                ("min_publish_interval",),
                default=None,
            )
        except Exception:
            gi_raw = None

        try:
            async with self.transaction() as conn:
                # Use the channel row as the common lifecycle mutex. Claim,
                # delete, recycle and completion all acquire it before posts.
                if DB_TYPE == "sqlite":
                    await self._execute_with_conn(
                        conn,
                        "UPDATE user_channels SET id = id WHERE id = ?",
                        channel_db_id,
                    )
                    channel_exists = await self._fetchval_with_conn(
                        conn,
                        "SELECT 1 FROM user_channels WHERE id = ?",
                        channel_db_id,
                    )
                else:
                    channel_exists = await self._fetchval_with_conn(
                        conn,
                        "SELECT id FROM user_channels WHERE id = ? FOR UPDATE",
                        channel_db_id,
                    )
                if not channel_exists:
                    logger.error(
                        "PUBLISH-COMPLETE-CHANNEL-MISSING channel=%s post=%s",
                        channel_db_id, post_id,
                    )
                    return False
                complete_sql = (
                    "UPDATE posts SET published = 1, "
                    "published_at = ?, fail_count = 0, "
                    "publish_claimed_at = NULL, publish_delivery_started = 0 "
                    "WHERE id = ? AND channel_db_id = ? AND published = 2"
                )
                complete_params = [now, post_id, channel_db_id]
                if claim_version is not None:
                    complete_sql += " AND publish_claim_version = ?"
                    complete_params.append(claim_version)
                updated = await self._execute_with_conn(
                    conn, complete_sql, *complete_params)
                if not updated:
                    # A connection can fail while reporting COMMIT even when
                    # PostgreSQL committed the transaction. Treat an already
                    # completed row as success so a confirmation retry is
                    # idempotent and never attempts another Telegram send.
                    already_completed = await self._fetchval_with_conn(
                        conn,
                        "SELECT 1 FROM posts WHERE id = ? "
                        "AND channel_db_id = ? AND published = 1",
                        post_id, channel_db_id, default=0,
                    )
                    if already_completed:
                        logger.info(
                            "PUBLISH-COMPLETE-ALREADY-APPLIED "
                            "post=%s channel=%s",
                            post_id, channel_db_id,
                        )
                        return True
                    logger.warning(
                        f"⚠️ mark_published_and_advance: "
                        f"المنشور {post_id} غير موجود أو لا يتبع القناة {channel_db_id}")
                    return False
                await self._execute_with_conn(
                    conn,
                    "INSERT INTO last_publish "
                    "(channel_db_id, last_publish_time) "
                    "VALUES (?, ?) "
                    "ON CONFLICT(channel_db_id) DO UPDATE SET "
                    "last_publish_time = excluded.last_publish_time",
                    channel_db_id, now)
                sched_cache_key = f"schedule_{channel_db_id}"
                row = await internal_cache.get(sched_cache_key)
                if row is None:
                    row = await self._fetchone_with_conn(
                        conn,
                        "SELECT schedule_type, interval_minutes, "
                        "interval_hours, interval_days, publish_time "
                        "FROM schedule WHERE channel_db_id = ?",
                        channel_db_id)
                    if row:
                        await internal_cache.set(
                            sched_cache_key, dict(row), ttl=60)
                if row is None:
                    row = {}
                elif not isinstance(row, dict):
                    row = dict(row)
                if row.get("schedule_type") == "specific_dates":
                    next_date = _compute_next_daily_publish_utc(
                        row.get("publish_time"),
                        now_utc=now,
                        last_publish_utc=now,
                    )
                else:
                    row["gi"] = (
                        gi_raw if gi_raw
                        else str(DEFAULT_PUBLISH_INTERVAL_MINUTES))
                    interval_sec = self._compute_publish_interval(row)
                    next_date = now + timedelta(seconds=interval_sec)
                await self._execute_with_conn(
                    conn,
                    "INSERT INTO schedule "
                    "(channel_db_id, next_publish_date) "
                    "VALUES (?, ?) "
                    "ON CONFLICT(channel_db_id) DO UPDATE SET "
                    "next_publish_date = excluded.next_publish_date",
                    channel_db_id, next_date)
            try:
                await internal_cache.invalidate(
                    f"schedule_{channel_db_id}")
            except Exception:
                pass
            try:
                if CACHE_AVAILABLE:
                    from cache import posts_cache as _pc
                    await _pc.invalidate(channel_db_id)
            except Exception as ce:
                logger.debug(f"posts_cache invalidate: {ce}")
            return True
        except Exception as e:
            logger.error(
                f"❌ mark_published_and_advance("
                f"ch={channel_db_id}, post={post_id}): {e}",
                exc_info=True)
            if raise_on_error:
                raise
            return False

    async def _verify_pairs_belong(
        self, conn, updates: List[Tuple[int, int]],
    ) -> List[Tuple[int, int]]:
        if not updates:
            return []
        valid: List[Tuple[int, int]] = []
        try:
            by_channel: Dict[int, List[int]] = defaultdict(list)
            for ch_id, post_id in updates:
                by_channel[ch_id].append(post_id)
            for ch_id, post_ids in by_channel.items():
                found_ids: Set[int] = set()
                for i in range(0, len(post_ids), MAX_SQL_IN_PARAMS):
                    chunk = post_ids[i: i + MAX_SQL_IN_PARAMS]
                    placeholders = ",".join(["?"] * len(chunk))
                    rows = await self._fetchall_with_conn(
                        conn,
                        "SELECT id FROM posts "
                        "WHERE channel_db_id = ? "
                        f"  AND id IN ({placeholders})",
                        ch_id, *chunk)
                    for r in (rows or []):
                        rid = r.get("id")
                        if rid is None:
                            continue
                        try:
                            found_ids.add(int(rid))
                        except (TypeError, ValueError):
                            logger.debug(
                                f"_verify_pairs_belong: id غير صالح "
                                f"{rid!r}")
                            continue
                for pid in post_ids:
                    if pid in found_ids:
                        valid.append((ch_id, pid))
                    else:
                        logger.warning(
                            f"⚠️ mark_published_batch: "
                            f"post_id={pid} لا ينتمي لـ "
                            f"channel={ch_id} — تم التخطي")
        except Exception as e:
            logger.error(
                f"❌ _verify_pairs_belong: {e} — "
                f"رفض جميع الأزواج ({len(updates)}) لضمان سلامة "
                f"البيانات")
            return []
        return valid

    async def mark_published_batch(
        self, updates: List[Tuple[int, int]],
    ) -> bool:
        if not updates:
            return True
        valid_updates: List[Tuple[int, int]] = []
        for item in updates:
            if not isinstance(item, (tuple, list)) or len(item) != 2:
                continue
            ch_id, post_id = item
            if ch_id is None or post_id is None:
                continue
            try:
                valid_updates.append((int(ch_id), int(post_id)))
            except (TypeError, ValueError):
                continue
        if not valid_updates:
            return True
        now = TimeUtils.utc_now()
        try:
            async with self.transaction() as conn:
                valid_updates = await self._verify_pairs_belong(
                    conn, valid_updates)
                if not valid_updates:
                    logger.warning(
                        "⚠️ mark_published_batch: كل الأزواج مرفوضة")
                    return False
                ch_ids = [ch_id for ch_id, _ in valid_updates]
                post_ids = [post_id for _, post_id in valid_updates]
                total_updated = 0
                for i in range(0, len(post_ids), MAX_SQL_IN_PARAMS):
                    chunk = post_ids[i: i + MAX_SQL_IN_PARAMS]
                    chunk_placeholders = ",".join(["?"] * len(chunk))
                    updated = await self._execute_with_conn(
                        conn,
                        "UPDATE posts SET published = 1, "
                        "published_at = ?, fail_count = 0 "
                        "WHERE id IN ({})".format(chunk_placeholders),
                        now, *chunk)
                    if isinstance(updated, int):
                        total_updated += updated
                if total_updated != len(post_ids):
                    logger.debug(
                        f"ℹ️ mark_published_batch: "
                        f"{total_updated}/{len(post_ids)} منشور محدّث")
                last_publish_params = [(ch_id, now) for ch_id in ch_ids]
                await self._executemany_with_conn(
                    conn,
                    "INSERT INTO last_publish "
                    "(channel_db_id, last_publish_time) "
                    "VALUES (?, ?) "
                    "ON CONFLICT(channel_db_id) DO UPDATE SET "
                    "last_publish_time = excluded.last_publish_time",
                    last_publish_params)
                schedule_map: Dict[int, Dict] = {}
                try:
                    unique_ch_ids = list(set(ch_ids))
                    for i in range(0, len(unique_ch_ids),
                                   MAX_SQL_IN_PARAMS):
                        chunk = unique_ch_ids[i: i + MAX_SQL_IN_PARAMS]
                        ch_placeholders = ",".join(["?"] * len(chunk))
                        rows = await self._fetchall_with_conn(
                            conn,
                            "SELECT channel_db_id, schedule_type, "
                            f"interval_minutes, interval_hours, "
                            f"interval_days, publish_time "
                            "FROM schedule "
                            "WHERE channel_db_id IN "
                            f"({ch_placeholders})",
                            *chunk)
                        for r in (rows or []):
                            ch_db_id_key = r.get("channel_db_id")
                            if ch_db_id_key is not None:
                                schedule_map[int(ch_db_id_key)] = r
                except Exception as se:
                    logger.debug(f"batch fetch schedules: {se}")
                gi_str: Optional[str] = None
                try:
                    gi_str = await self._fetchval_with_conn(
                        conn, _sql_get_setting_value(),
                        "min_publish_interval")
                except Exception:
                    pass
                if not gi_str:
                    gi_str = str(DEFAULT_PUBLISH_INTERVAL_MINUTES)
                schedule_params: List[Tuple[int, Any]] = []
                for ch_id in ch_ids:
                    row = schedule_map.get(ch_id)
                    if row is None:
                        row = {"gi": gi_str}
                    else:
                        row = dict(row)
                        row["gi"] = gi_str
                    if row.get("schedule_type") == "specific_dates":
                        next_date = _compute_next_daily_publish_utc(
                            row.get("publish_time"),
                            now_utc=now,
                            last_publish_utc=now,
                        )
                    else:
                        interval_sec = self._compute_publish_interval(row)
                        next_date = now + timedelta(seconds=interval_sec)
                    schedule_params.append((ch_id, next_date))
                if schedule_params:
                    await self._executemany_with_conn(
                        conn,
                        "INSERT INTO schedule "
                        "(channel_db_id, next_publish_date) "
                        "VALUES (?, ?) "
                        "ON CONFLICT(channel_db_id) DO UPDATE SET "
                        "next_publish_date = "
                        "excluded.next_publish_date",
                        schedule_params)
            if CACHE_AVAILABLE:
                try:
                    from cache import posts_cache as _pc
                    for unique_ch in set(ch_ids):
                        try:
                            await _pc.invalidate(unique_ch)
                        except Exception:
                            pass
                except Exception as ce:
                    logger.debug(
                        f"posts_cache invalidate (batch): {ce}")
            try:
                for unique_ch in set(ch_ids):
                    await internal_cache.invalidate(
                        f"schedule_{unique_ch}")
            except Exception:
                pass
            return True
        except Exception as e:
            logger.error(
                f"❌ mark_published_batch("
                f"{len(valid_updates)} items): {e}",
                exc_info=True)
            return False

    async def update_last_publish(self, channel_db_id: int) -> bool:
        try:
            await self.execute(
                "INSERT OR REPLACE INTO last_publish "
                "(channel_db_id, last_publish_time) VALUES (?, ?)",
                (channel_db_id, TimeUtils.utc_now()))
            return True
        except Exception as e:
            logger.error(f"❌ update_last_publish: {e}")
            return False

    async def get_channels_to_publish(
        self, limit: int = 20,
    ) -> List[Dict]:
        now = TimeUtils.utc_now()
        owner_id = getattr(CONFIG, "PRIMARY_OWNER_ID", 0) or 0
        if USE_POSTGRES:
            if self._mv_available:
                now_mono = time.monotonic()
                if (now_mono - self._mv_last_refresh_mono
                        >= self._mv_refresh_cooldown):
                    try:
                        self._spawn_bg_task(self._maybe_refresh_mv())
                    except Exception as e:
                        logger.debug(f"MV refresh spawn: {e}")
            if self._mv_available:
                if _R_CHANNELS_TO_PUBLISH_SQL_PG is not None:
                    query = _R_CHANNELS_TO_PUBLISH_SQL_PG
                else:
                    query = _get_pg_query_fallback()
                return await self.fetchall(
                    query, (owner_id, now, limit))
            if _R_CHANNELS_TO_PUBLISH_SQL_PG_NO_MV is not None:
                logger.debug(
                    "ℹ️ PG: MV غير جاهز — استخدام PG_NO_MV fallback "
                    "(من mixin)")
                return await self.fetchall(
                    _R_CHANNELS_TO_PUBLISH_SQL_PG_NO_MV,
                    (now, owner_id, now, limit))
            logger.debug(
                "ℹ️ PG: MV غير جاهز — استخدام "
                "_get_pg_query_no_mv_fallback")
            return await self.fetchall(
                _get_pg_query_no_mv_fallback(),
                (now, owner_id, now, limit))
        elif USE_MYSQL:
            now_str = now.strftime("%Y-%m-%d %H:%M:%S")
            if _R_CHANNELS_TO_PUBLISH_SQL_MYSQL is not None:
                query = _R_CHANNELS_TO_PUBLISH_SQL_MYSQL
            else:
                query = _get_mysql_query_fallback()
            return await self.fetchall(
                query, (now_str, owner_id, now_str, limit))
        else:
            if _R_CHANNELS_TO_PUBLISH_SQL_SQLITE is not None:
                query = _R_CHANNELS_TO_PUBLISH_SQL_SQLITE
            else:
                query = _get_sqlite_query_fallback()
            return await self.fetchall(
                query, (now, owner_id, now, limit))

    async def expire_penalties(self) -> int:
        total_expired = 0
        BATCH = EXPIRED_PENALTIES_BATCH
        iterations = 0
        try:
            while True:
                iterations += 1
                if iterations > EXPIRE_PENALTIES_MAX_ITER:
                    logger.error(
                        f"❌ expire_penalties: بلغ سقف التكرارات "
                        f"({EXPIRE_PENALTIES_MAX_ITER}) — إيقاف "
                        f"(total_expired={total_expired})")
                    break
                batch_expired = 0
                got_rows = 0
                async with self.transaction() as conn:
                    if USE_POSTGRES:
                        batch_expired, got_rows = (
                            await self._expire_penalties_pg(conn, BATCH))
                    elif USE_MYSQL:
                        batch_expired, got_rows = (
                            await self._expire_penalties_mysql(
                                conn, BATCH))
                    else:
                        batch_expired, got_rows = (
                            await self._expire_penalties_sqlite(
                                conn, BATCH))
                total_expired += batch_expired
                if got_rows < BATCH or batch_expired == 0:
                    if (got_rows >= BATCH
                            and batch_expired == 0
                            and got_rows > 0):
                        logger.warning(
                            f"⚠️ expire_penalties: got_rows={got_rows} "
                            f"لكن batch_expired=0 — إيقاف لمنع "
                            f"حلقة لا نهائية (لا تقدّم فعلي)")
                    break
                await asyncio.sleep(0)
            try:
                async with self.transaction() as conn:
                    if USE_POSTGRES:
                        await conn.execute(
                            "DELETE FROM penalty_archive "
                            "WHERE archived_at IS NOT NULL "
                            f"AND archived_at < "
                            f"NOW() - INTERVAL "
                            f"'{PENALTY_ARCHIVE_RETENTION_DAYS} days'")
                    elif USE_MYSQL:
                        cursor = await conn.cursor()
                        try:
                            await cursor.execute(
                                "DELETE FROM penalty_archive "
                                "WHERE archived_at IS NOT NULL "
                                f"AND archived_at < "
                                f"UTC_TIMESTAMP() - INTERVAL "
                                f"{PENALTY_ARCHIVE_RETENTION_DAYS} DAY")
                        finally:
                            await cursor.close()
                    else:
                        await conn.execute(
                            "DELETE FROM penalty_archive "
                            "WHERE archived_at IS NOT NULL "
                            f"AND julianday('now') - "
                            f"julianday(archived_at) > "
                            f"{PENALTY_ARCHIVE_RETENTION_DAYS}")
            except Exception as ce:
                logger.warning(f"⚠️ تنظيف الأرشيف: {ce}")
            return total_expired
        except Exception as e:
            logger.error(
                "❌ expire_penalties failed "
                f"({type(e).__name__}): {e}", exc_info=True)
            raise

    async def get_user_penalty_count(
        self, user_id: int, chat_id: int,
        penalty_type: Optional[str] = None,
    ) -> int:
        query = (
            "SELECT COUNT(*) FROM user_penalties "
            "WHERE user_id = ? AND chat_id = ? "
            "AND status = 'active'")
        params = [user_id, chat_id]
        if penalty_type:
            query += " AND penalty_type = ?"
            params.append(penalty_type)
        return await self.fetchval(
            query, tuple(params), default=0)

    async def get_all_active_penalties(self) -> List[Dict]:
        return await self.fetchall(
            "SELECT * FROM user_penalties "
            "WHERE status = 'active' "
            f"LIMIT {MAX_ACTIVE_PENALTIES_FETCH}")

    async def add_penalty(
        self,
        user_id: int,
        chat_id: int,
        penalty_type: str,
        duration: int = 0,
        reason: str = "",
        issued_by: Optional[int] = None,
        username: str = "",
        first_name: str = "",
        chat_name: str = "",
        auto_register: bool = True,
    ) -> Optional[int]:
        if penalty_type not in self.VALID_PENALTY_TYPES:
            return None
        if duration < 0:
            duration = 0
        if duration > self.MAX_PENALTY_DURATION:
            duration = self.MAX_PENALTY_DURATION
        penalty_lock = await self._get_penalty_lock(user_id, chat_id)
        async with penalty_lock:
            try:
                user_ok = await self._ensure_user_exists(
                    user_id=user_id, username=username,
                    first_name=first_name,
                    auto_register=auto_register)
                if not user_ok:
                    return None
                group_ok = await self._ensure_group_exists(
                    chat_id=chat_id, chat_name=chat_name,
                    added_by=issued_by,
                    auto_register=auto_register)
                if not group_ok:
                    return None
                async with self.transaction() as conn:
                    start_time = TimeUtils.utc_now()
                    end_time = None
                    if duration > 0:
                        end_time = start_time + timedelta(
                            seconds=duration)

                    if USE_POSTGRES:
                        try:
                            if penalty_type != "warn":
                                row = await self._fetchone_with_conn(
                                    conn,
                                    """WITH removed AS (
                                         UPDATE user_penalties
                                         SET status = 'removed'
                                         WHERE user_id = $1
                                           AND chat_id = $2
                                           AND penalty_type = $3
                                           AND status = 'active'
                                         RETURNING id
                                       ),
                                       ins AS (
                                         INSERT INTO user_penalties
                                           (user_id, chat_id,
                                            penalty_type, duration,
                                            start_time, end_time,
                                            reason, issued_by,
                                            status, created_at)
                                         VALUES ($1, $2, $3, $4,
                                                 $5, $6, $7, $8,
                                                 'active', $5)
                                         RETURNING id
                                       )
                                       SELECT id FROM ins""",
                                    user_id, chat_id, penalty_type,
                                    duration, start_time, end_time,
                                    reason, issued_by)
                            else:
                                row = await self._fetchone_with_conn(
                                    conn,
                                    """INSERT INTO user_penalties
                                       (user_id, chat_id,
                                        penalty_type, duration,
                                        start_time, end_time,
                                        reason, issued_by,
                                        status, created_at)
                                       VALUES ($1, $2, $3, $4,
                                               $5, $6, $7, $8,
                                               'active', $5)
                                       RETURNING id""",
                                    user_id, chat_id, penalty_type,
                                    duration, start_time, end_time,
                                    reason, issued_by)
                            penalty_id = row["id"] if row else None
                        except Exception as _cte_e:
                            logger.warning(
                                f"⚠️ v7.7.73 FIX-DB31: CTE فشل "
                                f"({_cte_e}) — fallback للمسار "
                                f"التقليدي")
                            if penalty_type != "warn":
                                await self._execute_with_conn(
                                    conn,
                                    "UPDATE user_penalties "
                                    "SET status = 'removed' "
                                    "WHERE user_id = ? AND chat_id = ? "
                                    "AND penalty_type = ? "
                                    "AND status = 'active'",
                                    user_id, chat_id, penalty_type)
                            row = await self._fetchone_with_conn(
                                conn,
                                "INSERT INTO user_penalties "
                                "(user_id, chat_id, penalty_type, "
                                "duration, start_time, end_time, "
                                "reason, issued_by, status, created_at) "
                                "VALUES ($1, $2, $3, $4, $5, $6, $7, "
                                "$8, 'active', $9) RETURNING id",
                                user_id, chat_id, penalty_type,
                                duration, start_time, end_time,
                                reason, issued_by, start_time)
                            penalty_id = row["id"] if row else None
                    elif USE_MYSQL:
                        if penalty_type != "warn":
                            await self._execute_with_conn(
                                conn,
                                "UPDATE user_penalties "
                                "SET status = 'removed' "
                                "WHERE user_id = ? AND chat_id = ? "
                                "AND penalty_type = ? "
                                "AND status = 'active'",
                                user_id, chat_id, penalty_type)
                        cursor = await conn.cursor()
                        try:
                            await cursor.execute(
                                "INSERT INTO user_penalties "
                                "(user_id, chat_id, penalty_type, "
                                "duration, start_time, end_time, "
                                "reason, issued_by, status, "
                                "created_at) "
                                "VALUES (%s, %s, %s, %s, %s, %s, "
                                "%s, %s, 'active', %s)",
                                (user_id, chat_id, penalty_type,
                                 duration, start_time, end_time,
                                 reason, issued_by, start_time))
                            penalty_id = cursor.lastrowid
                        finally:
                            await cursor.close()
                    else:
                        if penalty_type != "warn":
                            await self._execute_with_conn(
                                conn,
                                "UPDATE user_penalties "
                                "SET status = 'removed' "
                                "WHERE user_id = ? AND chat_id = ? "
                                "AND penalty_type = ? "
                                "AND status = 'active'",
                                user_id, chat_id, penalty_type)
                        q_ins = _convert_placeholders(
                            "INSERT INTO user_penalties "
                            "(user_id, chat_id, penalty_type, "
                            "duration, start_time, end_time, "
                            "reason, issued_by, status, created_at) "
                            "VALUES (?,?,?,?,?,?,?,?,'active',?)")
                        p_ins = _adapt_params(
                            (user_id, chat_id, penalty_type,
                             duration, start_time, end_time,
                             reason, issued_by, start_time), q_ins)
                        cursor = await self._execute_with_logging(
                            q_ins, p_ins, conn,
                            lambda q2, p2: conn.execute(q2, p2))
                        try:
                            penalty_id = cursor.lastrowid
                        finally:
                            try:
                                await cursor.close()
                            except Exception:
                                pass
                    if issued_by is not None and penalty_id:
                        try:
                            await self._execute_with_conn(
                                conn,
                                "INSERT INTO admin_logs "
                                "(chat_id, admin_id, action, "
                                "target_id, reason, created_at) "
                                "VALUES (?,?,?,?,?,?)",
                                chat_id, issued_by,
                                f"penalty_{penalty_type}",
                                user_id, reason,
                                TimeUtils.utc_now())
                        except Exception:
                            pass
                    return penalty_id
            except Exception as e:
                logger.error(
                    f"❌ add_penalty: {e}", exc_info=True)
                return None

    async def remove_penalty(self, penalty_id: int) -> bool:
        async with self.transaction() as conn:
            exists = await self._fetchval_with_conn(
                conn,
                "SELECT 1 FROM user_penalties WHERE id = ?",
                penalty_id)
            if not exists:
                return False
            await self._execute_with_conn(
                conn,
                "UPDATE user_penalties SET status = 'removed' "
                "WHERE id = ?", penalty_id)
        return True

    async def remove_penalties_for_user(
        self, user_id: int, chat_id: int,
        penalty_type: Optional[str] = None,
    ) -> int:
        try:
            async with self.transaction() as conn:
                query = (
                    "UPDATE user_penalties "
                    "SET status = 'removed' "
                    "WHERE user_id = ? AND chat_id = ? "
                    "AND status = 'active'")
                params = [user_id, chat_id]
                if penalty_type:
                    query += " AND penalty_type = ?"
                    params.append(penalty_type)
                return await self._execute_with_conn(
                    conn, query, *params)
        except Exception as e:
            logger.error(
                f"❌ remove_penalties_for_user: {e}")
            return 0

    async def get_active_penalties(
        self, user_id: int,
        chat_id: Optional[int] = None,
        limit: int = MAX_ACTIVE_PENALTIES_FETCH,
    ) -> List[Dict]:
        query = (
            "SELECT * FROM user_penalties "
            "WHERE user_id = ? AND status = 'active'")
        params = [user_id]
        if chat_id:
            query += " AND chat_id = ?"
            params.append(chat_id)
        query += " ORDER BY end_time ASC LIMIT ?"
        params.append(limit)
        return await self.fetchall(query, tuple(params))


# =====================================================================
# 3.1) Fallback queries
# =====================================================================

def _truncate_sql(sql: Optional[str], max_len: int = 200) -> str:
    if not sql:
        return ""
    text = str(sql).replace("\n", " ").strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def _get_pg_query_fallback() -> str:
    return f"""
        SELECT uc.id, uc.channel_id, uc.user_id,
               u.auto_publish, u.auto_recycle,
               COALESCE(pc.published_count, 0)
                   AS published_count
        FROM user_channels uc
        JOIN users u ON uc.user_id = u.user_id
        LEFT JOIN schedule sch
            ON uc.id = sch.channel_db_id
        LEFT JOIN mv_active_user_limits a
            ON uc.user_id = a.user_id
        LEFT JOIN LATERAL (
            SELECT
                COUNT(*) FILTER (
                    WHERE p.published = 0
                      AND (p.fail_count IS NULL
                           OR p.fail_count < {MAX_POST_FAIL_COUNT})
                ) AS publishable_unpublished_count,
                COUNT(*) FILTER (
                    WHERE p.published = 1
                ) AS published_count
            FROM posts p
            WHERE p.channel_db_id = uc.id
        ) pc ON TRUE
        LEFT JOIN LATERAL (
            SELECT COUNT(*) AS channel_count
            FROM user_channels uc2
            WHERE uc2.user_id = uc.user_id
              AND uc2.banned = 0
        ) cc ON TRUE
        WHERE uc.banned = 0 AND u.banned = 0
          AND u.auto_publish = 1
          AND (a.user_id IS NOT NULL OR uc.user_id = $1)
          AND (sch.next_publish_date IS NULL
               OR sch.next_publish_date <= $2)
          AND (COALESCE(
                   pc.publishable_unpublished_count, 0
               ) > 0
               OR (u.auto_recycle = 1
                   AND COALESCE(
                       pc.published_count, 0
                   ) > 0))
          AND (a.user_id IS NULL
               OR COALESCE(
                   cc.channel_count, 0
               ) <= a.max_channels)
          AND (a.user_id IS NULL
               OR COALESCE(
                   pc.publishable_unpublished_count, 0
               ) <= a.max_posts)
        ORDER BY COALESCE(
            sch.next_publish_date, uc.created_at
        ) ASC
        LIMIT $3
    """


def _get_pg_query_no_mv_fallback() -> str:
    return f"""
        SELECT uc.id, uc.channel_id, uc.user_id,
               u.auto_publish, u.auto_recycle,
               COALESCE(pc.published_count, 0)
                   AS published_count
        FROM user_channels uc
        JOIN users u ON uc.user_id = u.user_id
        LEFT JOIN schedule sch
            ON uc.id = sch.channel_db_id
        LEFT JOIN LATERAL (
            SELECT MAX(p.max_channels) AS max_channels,
                   MAX(p.max_posts) AS max_posts
            FROM subscriptions s
            JOIN plans p ON s.plan_id = p.id
            WHERE s.user_id = uc.user_id
              AND s.status = 'active'
              AND s.end_date > $1
              AND p.is_active = 1
        ) a ON TRUE
        LEFT JOIN LATERAL (
            SELECT
                COUNT(*) FILTER (
                    WHERE p.published = 0
                      AND (p.fail_count IS NULL
                           OR p.fail_count < {MAX_POST_FAIL_COUNT})
                ) AS publishable_unpublished_count,
                COUNT(*) FILTER (
                    WHERE p.published = 1
                ) AS published_count
            FROM posts p
            WHERE p.channel_db_id = uc.id
        ) pc ON TRUE
        LEFT JOIN LATERAL (
            SELECT COUNT(*) AS channel_count
            FROM user_channels uc2
            WHERE uc2.user_id = uc.user_id
              AND uc2.banned = 0
        ) cc ON TRUE
        WHERE uc.banned = 0 AND u.banned = 0
          AND u.auto_publish = 1
          AND (a.max_channels IS NOT NULL OR uc.user_id = $2)
          AND (sch.next_publish_date IS NULL
               OR sch.next_publish_date <= $3)
          AND (COALESCE(
                   pc.publishable_unpublished_count, 0
               ) > 0
               OR (u.auto_recycle = 1
                   AND COALESCE(
                       pc.published_count, 0
                   ) > 0))
          AND (a.max_channels IS NULL
               OR COALESCE(
                   cc.channel_count, 0
               ) <= a.max_channels)
          AND (a.max_posts IS NULL
               OR COALESCE(
                   pc.publishable_unpublished_count, 0
               ) <= a.max_posts)
        ORDER BY COALESCE(
            sch.next_publish_date, uc.created_at
        ) ASC
        LIMIT $4
    """


def _get_mysql_query_fallback() -> str:
    return f"""
        SELECT uc.id, uc.channel_id, uc.user_id,
               u.auto_publish, u.auto_recycle,
               COALESCE(pc.published_count, 0)
                   AS published_count
        FROM user_channels uc
        JOIN users u ON uc.user_id = u.user_id
        LEFT JOIN schedule sch
            ON uc.id = sch.channel_db_id
        LEFT JOIN (
            SELECT s.user_id,
                   MAX(p.max_channels) AS max_channels,
                   MAX(p.max_posts) AS max_posts
            FROM subscriptions s
            JOIN plans p ON s.plan_id = p.id
            WHERE s.status = 'active' AND s.end_date > %s
              AND p.is_active = 1
            GROUP BY s.user_id
        ) a ON uc.user_id = a.user_id
        LEFT JOIN (
            SELECT user_id, COUNT(*) AS channel_count
            FROM user_channels WHERE banned = 0
            GROUP BY user_id
        ) cc ON uc.user_id = cc.user_id
        LEFT JOIN (
            SELECT channel_db_id,
                   SUM(CASE WHEN published = 0
                            AND (fail_count IS NULL
                                 OR fail_count < {MAX_POST_FAIL_COUNT})
                            THEN 1 ELSE 0 END)
                       AS publishable_unpublished_count,
                   SUM(CASE WHEN published = 1
                            THEN 1 ELSE 0 END)
                       AS published_count
            FROM posts GROUP BY channel_db_id
        ) pc ON uc.id = pc.channel_db_id
        WHERE uc.banned = 0 AND u.banned = 0
          AND u.auto_publish = 1
          AND (a.user_id IS NOT NULL
               OR uc.user_id = %s)
          AND (sch.next_publish_date IS NULL
               OR sch.next_publish_date <= %s)
          AND (COALESCE(
                   pc.publishable_unpublished_count, 0
               ) > 0
               OR (u.auto_recycle = 1
                   AND COALESCE(
                       pc.published_count, 0
                   ) > 0))
          AND (a.user_id IS NULL
               OR COALESCE(
                   cc.channel_count, 0
               ) <= a.max_channels)
          AND (a.user_id IS NULL
               OR COALESCE(
                   pc.publishable_unpublished_count, 0
               ) <= a.max_posts)
        ORDER BY COALESCE(
            sch.next_publish_date, uc.created_at
        ) ASC
        LIMIT %s
    """


def _get_sqlite_query_fallback() -> str:
    return f"""
        WITH active_subs AS (
            SELECT s.user_id,
                   MAX(p.max_channels) AS max_channels,
                   MAX(p.max_posts) AS max_posts
            FROM subscriptions s
            JOIN plans p ON s.plan_id = p.id
            WHERE s.status = 'active' AND s.end_date > ?
              AND p.is_active = 1
            GROUP BY s.user_id
        ),
        channel_counts AS (
            SELECT user_id,
                   COUNT(*) AS channel_count
            FROM user_channels WHERE banned = 0
            GROUP BY user_id
        ),
        post_counts AS (
            SELECT channel_db_id,
                   SUM(CASE WHEN published = 0
                            AND (fail_count IS NULL
                                 OR fail_count < {MAX_POST_FAIL_COUNT})
                            THEN 1 ELSE 0 END)
                       AS publishable_unpublished_count,
                   SUM(CASE WHEN published = 1
                            THEN 1 ELSE 0 END)
                       AS published_count
            FROM posts GROUP BY channel_db_id
        )
        SELECT uc.id, uc.channel_id, uc.user_id,
               u.auto_publish, u.auto_recycle,
               COALESCE(pc.published_count, 0)
                   AS published_count
        FROM user_channels uc
        JOIN users u ON uc.user_id = u.user_id
        LEFT JOIN schedule sch
            ON uc.id = sch.channel_db_id
        LEFT JOIN active_subs a
            ON uc.user_id = a.user_id
        LEFT JOIN channel_counts cc
            ON uc.user_id = cc.user_id
        LEFT JOIN post_counts pc
            ON uc.id = pc.channel_db_id
        WHERE uc.banned = 0 AND u.banned = 0
          AND u.auto_publish = 1
          AND (a.user_id IS NOT NULL OR uc.user_id = ?)
          AND (sch.next_publish_date IS NULL
               OR sch.next_publish_date <= ?)
          AND (COALESCE(
                   pc.publishable_unpublished_count, 0
               ) > 0
               OR (u.auto_recycle = 1
                   AND COALESCE(
                       pc.published_count, 0
                   ) > 0))
          AND (a.user_id IS NULL
               OR COALESCE(
                   cc.channel_count, 0
               ) <= a.max_channels)
          AND (a.user_id IS NULL
               OR COALESCE(
                   pc.publishable_unpublished_count, 0
               ) <= a.max_posts)
        ORDER BY COALESCE(
            sch.next_publish_date, uc.created_at
        ) ASC
        LIMIT ?
    """


# =====================================================================
# 4) كائن عالمي
# =====================================================================

DB = Database()


def _verify_analytics_methods() -> bool:
    required = [
        "get_user_growth",
        "get_top_channels",
        "get_channel_success_rate",
        "get_publish_stats",
        "get_subscription_rate",
        "get_pool_live",
        "get_slowest_queries",
        "get_slow_queries",
        "get_dead_tuples",
        "get_table_sizes",
        "get_indexes_info",
        "get_autovacuum_settings",
        "get_maintenance_recommendations",
        "get_db_diagnostics",
        "get_idle_tx_info",
        "get_idle_tx_status_info",
    ]
    missing = [m for m in required if not hasattr(Database, m)]

    if not missing:
        logger.info(
            f"✅ v7.7.65: كل دوال التحليلات ({len(required)}) "
            f"متاحة في Database"
        )
        return True

    logger.error(
        "╔══════════════════════════════════════════════════════╗\n"
        "║  🚨 AnalyticsMixin لم يُحمَّل بشكل صحيح!              ║\n"
        "╚══════════════════════════════════════════════════════╝"
    )
    logger.error(
        f"❌ v7.7.65: ينقص Database {len(missing)} دالة تحليلات"
    )
    logger.error(f"📋 الدوال المفقودة: {missing}")
    logger.error(
        f"⚠️ ANALYTICS_MIXIN_AVAILABLE="
        f"{ANALYTICS_MIXIN_AVAILABLE}"
    )

    logger.warning(
        "🔧 v7.7.65: محاولة ربط طارئ يدوي لكل دوال AnalyticsMixin..."
    )
    try:
        import database_analytics as _da
        bound = 0
        for _name in dir(_da.AnalyticsMixin):
            if _name.startswith("__"):
                continue
            try:
                _fn = getattr(_da.AnalyticsMixin, _name)
            except Exception:
                continue
            if callable(_fn) and not hasattr(Database, _name):
                try:
                    setattr(Database, _name, _fn)
                    bound += 1
                except Exception as _be:
                    logger.debug(
                        f"فشل ربط {_name}: {_be}"
                    )
        if bound:
            logger.warning(
                f"🔧 v7.7.65: رُبطت {bound} دالة تحليلات يدوياً"
            )
            still_missing = [
                m for m in required if not hasattr(Database, m)
            ]
            if not still_missing:
                logger.info(
                    f"✅ v7.7.65: كل دوال التحليلات "
                    f"({len(required)}) أصبحت متاحة بعد الربط اليدوي"
                )
                return True
            else:
                logger.error(
                    f"❌ v7.7.65: رغم الربط، ما زال ينقص: "
                    f"{still_missing}"
                )
    except Exception as _be:
        logger.error(
            f"❌ v7.7.65: الربط اليدوي فشل تماماً: {_be}",
            exc_info=True,
        )

    logger.error(
        "🔍 تشخيص إضافي — تحقق من:\n"
        "   1. هل database_analytics.py موجود في نفس المجلد؟\n"
        "   2. هل يُستورد بنجاح؟ جرّب:\n"
        "      python3 -c 'from database_analytics import AnalyticsMixin'\n"
        "   3. راجع أي أخطاء سابقة من _load_mixin في السجل"
    )
    return False


_verify_analytics_methods()


async def get_db() -> Database:
    return DB


async def initialize_db() -> bool:
    return await DB.initialize_db()


# =====================================================================
# 5) __all__
# =====================================================================

__all__ = [
    "DB", "Database", "TimeUtils", "get_db", "initialize_db",
    "DB_TYPE", "USE_POSTGRES", "USE_MYSQL", "DATABASE_URL", "UTC",
    "GLOBAL_CHAT_ID", "DEFAULT_PUBLISH_INTERVAL_MINUTES",
    "PUBLISH_POLLING_COMPENSATION_SECONDS",
    "MAX_POST_FAIL_COUNT", "PENALTY_ARCHIVE_RETENTION_DAYS",
    "SUB_CACHE_TTL", "EXPIRED_PENALTIES_BATCH",
    "EXPIRE_PENALTIES_MAX_ITER",
    "HEAVY_TABLES_FOR_AUTOVACUUM", "SMALL_TABLES_FOR_AUTOVACUUM",
    "IMPORT_MASS_DELETE_MIN_ABSOLUTE", "IMPORT_MASS_DELETE_MAX_RATIO",
    "DB_SIZE_CACHE_TTL",
    "IMPORT_MARKER_ADDED_BY",
    "MAX_SQL_IN_PARAMS",
    "PG_MAX_INACTIVE_LIFETIME",
    "PG_CONN_PING_IDLE_THRESHOLD",
    "PG_CONN_PING_TIMEOUT",
    "PG_TCP_KEEPIDLE", "PG_TCP_KEEPINTVL", "PG_TCP_KEEPCNT",
    "PG_STATEMENT_TIMEOUT_MS", "PG_IDLE_TX_TIMEOUT_MS",
    "PG_COMMAND_TIMEOUT",
    "PG_ROLLBACK_ON_RETURN_TIMEOUT",
    "PG_STATEMENT_CACHE_SIZE",
    "PG_MAX_CACHED_STATEMENT_LIFETIME",
    "IDLE_TX_AUDIT_ENABLED",
    "IDLE_TX_AUDIT_INTERVAL_SEC",
    "IDLE_TX_AUDIT_MIN_SECONDS",
    "IDLE_TX_AUDIT_ALERT_THRESHOLD",
    "IDLE_TX_AUDIT_APP_FILTER",
    "IDLE_TX_AUDIT_MAX_ITEMS",
    "IDLE_TX_AUDIT_LOG_EVERY",
    "IDLE_TX_AUDIT_QUERY_TRUNCATE",
    "internal_cache", "InternalQueryCache", "SimpleCache",
    "SettingsCache",
    "user_cache", "banned_words_cache", "settings_cache",
    "channels_cache", "groups_cache", "auth_cache", "posts_cache",
    "invalidate_user_cache", "clear_all_caches",
    "get_cache_stats", "cache_cleanup_task", "CACHE_AVAILABLE",
    "KNOWN_UNIQUE_FALLBACK",
    "_SERIAL_AUDIT_TABLES",
    "_clone_start_data", "_create_pool_with_retry",
    "_FactoryFailed",
    "_sql_get_setting_value",
    "_normalize_params",
    "_pg_in_transaction",
    "_find_values_end", "_insert_before_returning",
    "_replace_excluded_with_values",
    "_get_unique_columns", "_find_best_conflict_target",
    "_convert_placeholders", "_convert_insert_or_ignore",
    "_convert_insert_or_replace", "_convert_upsert",
    "_adapt_params", "_table_exists",
    "_truncate_sql",
    "_get_pg_query_fallback", "_get_pg_query_no_mv_fallback",
    "_get_mysql_query_fallback", "_get_sqlite_query_fallback",
    "REFACTOR_MIXIN_AVAILABLE",
    "CACHES_MODULE_AVAILABLE",
    "MIGRATIONS_MIXIN_AVAILABLE",
    "_MIGRATIONS_TYPES",
    "_compute_migrations_signature",
    "_validate_column_def",
    "_ALLOWED_COLUMN_TYPES",
    "_ALLOWED_COL_KEYWORDS",
    "_ASYNC_MYSQL_ERROR",
    "_FROZENSET_WARN_SITES",
    "_verify_analytics_methods",
    "_load_mixin",
    "ANALYTICS_MIXIN_AVAILABLE",
    "_CONFLICT_TARGET_CACHE",
    "_CONFLICT_TARGET_CACHE_MAX",
    "_USER_EXISTS_CACHE",
    "_USER_EXISTS_CACHE_TTL",
]


# =====================================================================
# LOAD BEACON — v7.7.76
# =====================================================================

try:
    _analytics_status = (
        "✅" if hasattr(Database, "get_user_growth") else "❌")
    _tcp_status = getattr(DB, "_tcp_keepalive_applied", False)
    logger.info(
        "🛡️ database.py v7.7.76 FK-DEV-SUBSCRIPTION-FIX loaded | "
        "DB=%s | Analytics=%s (available=%s) | "
        "Migrations=%s | Refactor=%s | Caches=%s | "
        "Idle-TX-Audit=%s (interval=%.0fs, threshold=%d) | "
        "PG-rollback-on-return=%.1fs | "
        "PG-stmt-cache=%d (pooled=%s) | "
        "PG-max-inactive=%.0fs | "
        "PG-ping-idle=%.0fs | "
        "TCP-keepalive=%s | "
        "SLOW_QUERY_FULL_STACK=%s | "
        "USER_EXISTS_CACHE_TTL=%.0fs | "
        "CONFLICT_TARGET_CACHE_MAX=%d | "
        "SERIAL_AUDIT_TABLES=%d | "
        "Fixes: "
        "DB40 (FK dev subscription) ← NEW، "
        "DB39 (serial audit)، "
        "DB33..DB38 (v7.7.74)، "
        "DB27..DB32 (v7.7.73)، "
        "DB23..DB26 (v7.7.72)، "
        "DB20..DB22 (v7.7.71)، "
        "DB19 (v7.7.70)، "
        "DB16..DB18 (v7.7.69)، "
        "DB11..DB15 (v7.7.68)، "
        "DB5..DB9 (v7.7.67)، "
        "MIXIN-1/2/3 (v7.7.65)، "
        "E1..E8 (v7.7.64) | IN chunking max=%d",
        DB_TYPE.upper(),
        _analytics_status,
        "yes" if ANALYTICS_MIXIN_AVAILABLE else "no",
        "yes" if MIGRATIONS_MIXIN_AVAILABLE else "no",
        "yes" if REFACTOR_MIXIN_AVAILABLE else "no",
        "yes" if CACHES_MODULE_AVAILABLE else "no",
        "on" if IDLE_TX_AUDIT_ENABLED else "off",
        IDLE_TX_AUDIT_INTERVAL_SEC,
        IDLE_TX_AUDIT_ALERT_THRESHOLD,
        PG_ROLLBACK_ON_RETURN_TIMEOUT,
        PG_STATEMENT_CACHE_SIZE,
        "yes" if _PG_IS_POOLED else "no",
        PG_MAX_INACTIVE_LIFETIME,
        PG_CONN_PING_IDLE_THRESHOLD,
        "✅ APPLIED" if _tcp_status else "❌ NOT APPLIED",
        "on" if SLOW_QUERY_FULL_STACK else "off (fast path)",
        _USER_EXISTS_CACHE_TTL,
        _CONFLICT_TARGET_CACHE_MAX,
        len(_SERIAL_AUDIT_TABLES),
        MAX_SQL_IN_PARAMS,
    )
except Exception:
    pass
# FIX-PENALTY-MIGRATE-V5776
