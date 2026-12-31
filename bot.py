#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🌿 Relax Manager – البوت الرئيسي (bot.py v5.7.26-REMOVE-HOTFIX)
================================================================================
🆕 v5.7.26 (فوق v5.7.25):
    🔴 REMOVE-HOTFIX-PUBLISHED-TRUE:
       أُزيل استيراد `hotfix_published_true` نهائياً. الإصلاح الدائم
       نُشر في handlers/handlers_callback.py (commit f8f3846) فأصبح
       الـ hotfix كوداً ميتاً. لكن المشكلة الأهم: كان يُغلِّف كل دوال
       DB (fetchone/fetchall/fetchval/execute/executemany) فيظهر موقع
       `hotfix_published_true.py:160` في كل SQL trace بدل الموقع الحقيقي
       للاستعلام البطيء — مما أعاق تشخيص الأداء. بعد الإزالة، تُظهر
       التحذيرات المواقع الفعلية (handlers_message.py, utils.py, ...).

       الأمان:
         • grep أكد عدم وجود أي `published = TRUE` فعلي في الكود
           (كل النتائج تعليقات/docstrings فقط)
         • 🆕 v5.7.28: apply_fix_published_true.py حُذف نهائياً + سطر
           Dockerfile المُستدعِي له. الإصلاح مُطبَّق مباشرةً في
           handlers/handlers_callback.py:891 (FIX-PUBLISHED-TRUE v9.7.32).

    ✅ محفوظ من v5.7.25:
        - FIX-PUBLISHED-TRUE (الإصلاح الدائم في handlers_callback.py)
    ✅ محفوظ من v5.7.24:
        - FIX-PUBLISHED-TRUE (cmd_posts_stats: TRUE → 1)
    ✅ محفوظ من v5.7.23:
        - FIX-UPDATER-STOP
    ✅ محفوظ من v5.7.22:
        - STAGGER-BG-TASKS (0.4s)
        - ADMIN-COLLECT-TIMEOUT (10s)
    ✅ مُزال في v5.7.27:
        - INDEX-HINTS (كانت توصيات خاطئة — أعمدة غير موجودة)
    ✅ محفوظ من v5.7.21:
        - EARLY-HEALTH-SERVER
        - SAFE-CATCHALL
        - BG-MANAGED-BOTS
        - BG-COMMANDS
        - REUSE-RUNNER

v5.7.25 — محفوظ.
v5.7.24 — محفوظ.
v5.7.23 — محفوظ.
v5.7.22 — محفوظ.
v5.7.21 — محفوظ.
v5.7.20 — محفوظ.
v5.7.19 — محفوظ.
v5.7.18 — محفوظ.
v5.7.17 — محفوظ.
v5.7.16 — محفوظ.
v5.7.15 — محفوظ.
================================================================================
"""

import asyncio
import os
import logging
import traceback
import json
import re
import signal
import sys
import time
import aiohttp
import functools
from datetime import datetime, timedelta, timezone
from html import escape as _html_escape
from urllib.parse import urlparse
from typing import Set, Any, Dict, Optional, List, Tuple, Callable, Awaitable
from aiohttp import web

from health_state import is_ready as _is_health_ready, set_ready as _set_health_ready

def _pending_detector_executor_shutdown_task():
    """Return the retained default-executor shutdown task while it is active."""
    if not _DETECTORS_HAS_SHUTDOWN_HELPER or _detectors_module is None:
        return None
    try:
        task = getattr(
            _detectors_module, "_DEFAULT_EXECUTOR_SHUTDOWN_TASK", None
        )
        return task if task is not None and not task.done() else None
    except Exception:
        logger.exception("Could not inspect retained detector shutdown task")
        return None


async def _cancel_and_drain_pending_tasks(
    tasks, timeout: float = 5.0, label: str = "event-loop",
    preserve_tasks=None,
) -> bool:
    """Cancel pending tasks except explicitly retained shutdown dependencies."""
    preserved = set(preserve_tasks or ())
    pending = {
        task for task in tasks
        if task is not None and not task.done() and task not in preserved
    }
    if preserved:
        logger.warning(
            "%d retained shutdown task(s) excluded from cancellation",
            len(preserved),
        )
    if not pending:
        return True
    for task in pending:
        task.cancel()
    try:
        _done, still_pending = await asyncio.wait(
            pending, timeout=max(0.0, float(timeout))
        )
    except asyncio.CancelledError:
        logger.warning("%s final task drain was cancelled", label)
        return False
    if still_pending:
        logger.error(
            "%d task(s) remain after %s shutdown grace period (%.1fs); "
            "event-loop teardown may interrupt them",
            len(still_pending), label, timeout,
        )
        return False
    return True


if __name__ == "__main__":
    _existing_bot = sys.modules.get('bot')
    _main_mod = sys.modules.get('__main__')
    if _main_mod is None:
        print("🔴 __main__ not in sys.modules", file=sys.stderr)
    elif _existing_bot is None:
        sys.modules['bot'] = _main_mod
        print("🔗 sys.modules['bot'] = __main__", file=sys.stderr)
    elif _existing_bot is not _main_mod:
        print("🔴 sys.modules['bot'] already exists as SEPARATE", file=sys.stderr)

from telegram import (
    BotCommandScopeAllPrivateChats, BotCommandScopeAllGroupChats,
    BotCommandScopeChat, BotCommandScopeDefault,
    Update as _TgUpdate,
)

try:
    from telegram import ReplyParameters
    _HAS_REPLY_PARAMETERS = True
except ImportError:
    ReplyParameters = None
    _HAS_REPLY_PARAMETERS = False

from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ChatJoinRequestHandler, filters, PreCheckoutQueryHandler,
)

try:
    from telegram.request import HTTPXRequest
    _HAS_HTTPX_REQUEST = True
except ImportError:
    HTTPXRequest = None
    _HAS_HTTPX_REQUEST = False

try:
    from telegram.ext import TypeHandler
    _HAS_TYPE_HANDLER = True
except ImportError:
    TypeHandler = None
    _HAS_TYPE_HANDLER = False

_DB_DIAG_AVAILABLE = False
_DB_DIAG_VERSION = None
_MARK_PROCESS_START_FN = None
_DB_DIAG_IMPORT_ERROR = None

try:
    import db_diagnostics as _db_diag_mod
    _DB_DIAG_AVAILABLE = True
    _DB_DIAG_VERSION = getattr(_db_diag_mod, "VERSION", "unknown")
    _MARK_PROCESS_START_FN = getattr(_db_diag_mod, "mark_process_start", None)
    if not callable(_MARK_PROCESS_START_FN):
        _MARK_PROCESS_START_FN = None
except ImportError as _e_dbdiag:
    _DB_DIAG_IMPORT_ERROR = str(_e_dbdiag)
except Exception as _e_dbdiag:
    _DB_DIAG_IMPORT_ERROR = f"unexpected: {_e_dbdiag}"

_AUTOTUNE_AVAILABLE = False
try:
    from db_diagnostics import ensure_autovacuum_tuning as _fn_autotune
    _AUTOTUNE_AVAILABLE = callable(_fn_autotune)
except ImportError:
    _fn_autotune = None
    _AUTOTUNE_AVAILABLE = False
except Exception:
    _fn_autotune = None
    _AUTOTUNE_AVAILABLE = False

_DB_ERRORS_AVAILABLE = False
_fn_diagnose_with_errors = None
_fn_diagnose_findings_only = None
_fn_get_fixable_warnings = None
_fn_execute_fix = None

try:
    from db_diagnostics import (
        diagnose_with_errors as _fn_diagnose_with_errors,
        diagnose_findings_only as _fn_diagnose_findings_only,
        get_fixable_warnings as _fn_get_fixable_warnings,
        execute_fix as _fn_execute_fix,
    )
    _DB_ERRORS_AVAILABLE = (
        callable(_fn_diagnose_with_errors)
        and callable(_fn_diagnose_findings_only)
    )
except ImportError:
    _fn_diagnose_with_errors = None
    _fn_diagnose_findings_only = None
    _fn_get_fixable_warnings = None
    _fn_execute_fix = None
    _DB_ERRORS_AVAILABLE = False
except Exception:
    _fn_diagnose_with_errors = None
    _fn_diagnose_findings_only = None
    _fn_get_fixable_warnings = None
    _fn_execute_fix = None
    _DB_ERRORS_AVAILABLE = False

from config import CONFIG
from database import DB, initialize_db, TimeUtils, DB_TYPE

# ═══════════════════════════════════════════════════════════════════════════
# 🆕 v5.7.26 REMOVE-HOTFIX-PUBLISHED-TRUE:
# hotfix_published_true.py كان يُغلِّف كل دوال DB (fetchone/fetchall/
# fetchval/execute/executemany) لاستبدال `published = TRUE` → `published = 1`
# تلقائياً. الإصلاح الدائم نُشر في handlers/handlers_callback.py (commit
# f8f3846) فأصبح الـ hotfix كوداً ميتاً. لكن الأخطر: كان يُخفي موقع
# الاستعلام الحقيقي في الـ SQL trace (كل الاستعلامات تُظهر
# hotfix_published_true.py:160 بدل الموقع الفعلي)، مما أعاق تشخيص
# الاستعلامات البطيئة. أُزيل الآن — لا يوجد أي `published = TRUE` فعلي
# في الكود (verified via grep، كلها تعليقات توضيحية فقط).
# ═══════════════════════════════════════════════════════════════════════════

from handlers import CommandHandlers, CallbackHandlers, MessageHandlers, chat_member

register_membership_handlers = None
_MEMBERSHIP_AVAILABLE = False
_MEMBERSHIP_IMPORT_ERROR = None
_MEMBERSHIP_SOURCE = None

try:
    from handlers_membership import register_handlers as _r1
    register_membership_handlers = _r1
    _MEMBERSHIP_AVAILABLE = True
    _MEMBERSHIP_SOURCE = 'standalone'
except ImportError as _e1:
    try:
        from handlers.handlers_membership import register_handlers as _r2
        register_membership_handlers = _r2
        _MEMBERSHIP_AVAILABLE = True
        _MEMBERSHIP_SOURCE = 'standalone'
    except ImportError as _e2:
        try:
            from handlers_callback import register_membership_handlers as _r3
            register_membership_handlers = _r3
            _MEMBERSHIP_AVAILABLE = True
            _MEMBERSHIP_SOURCE = 'embedded'
        except ImportError as _e3:
            try:
                from handlers.handlers_callback import register_membership_handlers as _r4
                register_membership_handlers = _r4
                _MEMBERSHIP_AVAILABLE = True
                _MEMBERSHIP_SOURCE = 'embedded'
            except ImportError as _e4:
                _MEMBERSHIP_IMPORT_ERROR = f"standalone: {_e1}/{_e2} | embedded: {_e3}/{_e4}"

_ANALYTICS_HANDLERS_AVAILABLE = False
_ANALYTICS_HANDLERS_IMPORT_ERROR = None
_handle_analytics_callback = None
_show_analytics_menu = None
_cmd_fullhealth = None
_cmd_latency = None
_register_analytics_handlers = None
_ANALYTICS_REGISTER_AVAILABLE = False

try:
    from handlers.handlers_analytics import (
        handle_analytics_callback as _handle_analytics_callback,
        show_analytics_menu as _show_analytics_menu,
        cmd_fullhealth as _cf,
        cmd_latency as _cl,
    )
    _cmd_fullhealth = _cf
    _cmd_latency = _cl
    _ANALYTICS_HANDLERS_AVAILABLE = True
except ImportError as _e_an1:
    try:
        from handlers_analytics import (
            handle_analytics_callback as _handle_analytics_callback,
            show_analytics_menu as _show_analytics_menu,
            cmd_fullhealth as _cf,
            cmd_latency as _cl,
        )
        _cmd_fullhealth = _cf
        _cmd_latency = _cl
        _ANALYTICS_HANDLERS_AVAILABLE = True
    except ImportError as _e_an2:
        _ANALYTICS_HANDLERS_IMPORT_ERROR = f"{_e_an1} | {_e_an2}"

try:
    from handlers.handlers_analytics import register_handlers as _ra1
    if callable(_ra1):
        _register_analytics_handlers = _ra1
        _ANALYTICS_REGISTER_AVAILABLE = True
except ImportError:
    try:
        from handlers_analytics import register_handlers as _ra2
        if callable(_ra2):
            _register_analytics_handlers = _ra2
            _ANALYTICS_REGISTER_AVAILABLE = True
    except ImportError:
        pass
except Exception:
    pass

_SPAM_DETECTOR_AVAILABLE = False
_SPAM_DETECTOR_IMPORT_ERROR = None
_SPAM_DETECTOR_VERSION = None
_SPAM_DETECTOR_LAYERS_COUNT = 0
_detectors_module = None

for _mod_path in ("handlers_message_detectors", "handlers.handlers_message_detectors"):
    try:
        from importlib import import_module
        _detectors_module = import_module(_mod_path)
        _SPAM_DETECTOR_AVAILABLE = True
        break
    except ImportError as _e:
        _SPAM_DETECTOR_IMPORT_ERROR = str(_e)
    except Exception as _e:
        _SPAM_DETECTOR_IMPORT_ERROR = f"unexpected: {_e}"

_shutdown_detector_pool_fn = None
_install_default_executor_fn = None
_shutdown_default_executor_fn = None
_DETECTORS_HAS_SHUTDOWN_HELPER = False
_DETECTORS_HAS_INSTALL_HELPER = False

if _SPAM_DETECTOR_AVAILABLE and _detectors_module is not None:
    try:
        _SPAM_DETECTOR_VERSION = getattr(_detectors_module, "_DETECTORS_VERSION", None)
        _lw = getattr(_detectors_module, "LAYER_WEIGHTS", {})
        _SPAM_DETECTOR_LAYERS_COUNT = len(_lw) if isinstance(_lw, dict) else 0
    except Exception:
        pass
    try:
        _shutdown_detector_pool_fn = getattr(_detectors_module, "_shutdown_shared_pool", None)
        _shutdown_default_executor_fn = getattr(_detectors_module, "shutdown_default_executor", None)
        _install_default_executor_fn = getattr(_detectors_module, "install_default_executor", None)
        _DETECTORS_HAS_SHUTDOWN_HELPER = callable(_shutdown_default_executor_fn)
        _DETECTORS_HAS_INSTALL_HELPER = callable(_install_default_executor_fn)
    except Exception:
        pass

_SECURITY_BRIDGE_AVAILABLE = False
_SB_IMPORT_ERROR = None
try:
    from utils import (
        SECURITY_TOGGLE_MAP, NEW_SECURITY_DEFAULTS, get_security_settings,
        invalidate_security_settings_cache, should_delete_by_security, check_all_security,
    )
    _SECURITY_BRIDGE_AVAILABLE = True
except ImportError as _sb_e:
    _SB_IMPORT_ERROR = str(_sb_e)
except Exception as _sb_e:
    _SB_IMPORT_ERROR = f"unexpected: {_sb_e}"

try:
    from database_tables import (
        _cleanup_old_admin_logs_postgres as _cleanup_admin_logs_pg,
        _cleanup_old_admin_logs_sqlite as _cleanup_admin_logs_sqlite,
        _cleanup_old_admin_logs_mysql as _cleanup_admin_logs_mysql,
        ADMIN_LOGS_RETENTION_DAYS, ADMIN_LOGS_MAX_ROWS,
    )
    _ADMIN_LOGS_CLEANUP_AVAILABLE = True
except ImportError as _e:
    _cleanup_admin_logs_pg = None
    _cleanup_admin_logs_sqlite = None
    _cleanup_admin_logs_mysql = None
    ADMIN_LOGS_RETENTION_DAYS = 30
    ADMIN_LOGS_MAX_ROWS = 5000
    _ADMIN_LOGS_CLEANUP_AVAILABLE = False

register_delete_confirmation = None
_CH_DELETE_AVAILABLE = False
_CH_DELETE_IMPORT_ERROR = None

try:
    from handlers.handlers_channels_delete import register_delete_confirmation as _r
    register_delete_confirmation = _r
    _CH_DELETE_AVAILABLE = True
except ImportError:
    try:
        from handlers_channels_delete import register_delete_confirmation as _r
        register_delete_confirmation = _r
        _CH_DELETE_AVAILABLE = True
    except ImportError as _e2:
        _CH_DELETE_IMPORT_ERROR = str(_e2)

from handlers.handlers_channels_list import register_channels_list_handlers

try:
    from handlers.handlers_nav_fix import register_nav_fix
    _NAV_FIX_AVAILABLE = True
except ImportError:
    try:
        from handlers_nav_fix import register_nav_fix
        _NAV_FIX_AVAILABLE = True
    except ImportError:
        register_nav_fix = None
        _NAV_FIX_AVAILABLE = False

from handlers.handlers_message import (
    GroupRateLimiterManager,
    register_shutdown_handlers as _register_message_shutdown,
    shutdown_log_dispatcher as _shutdown_log_dispatcher,
    shutdown_bg_tasks as _shutdown_bg_tasks,
    shutdown_delete_tasks as _shutdown_delete_tasks,
    handle_autoblocked_command as _handle_autoblocked_command,
)

_warmup_detectors_pool_fn = None
_HAS_WARMUP_DETECTORS = False

try:
    from handlers.handlers_message import warmup_detectors_pool as _w
    if callable(_w):
        _warmup_detectors_pool_fn = _w
        _HAS_WARMUP_DETECTORS = True
except ImportError:
    try:
        from handlers_message import warmup_detectors_pool as _w
        if callable(_w):
            _warmup_detectors_pool_fn = _w
            _HAS_WARMUP_DETECTORS = True
    except ImportError:
        pass

_HAS_DB_IDLE_CMD = False
_handle_db_idle_command = None

try:
    from handlers.handlers_message import handle_db_idle_command as _h
    _handle_db_idle_command = _h
    _HAS_DB_IDLE_CMD = True
except ImportError:
    try:
        from handlers_message import handle_db_idle_command as _h
        _handle_db_idle_command = _h
        _HAS_DB_IDLE_CMD = True
    except ImportError:
        pass

_HAS_CACHE_STATS_CMD = False
_handle_cache_stats_command = None

try:
    from handlers.handlers_message import handle_cache_stats_command as _h
    _handle_cache_stats_command = _h
    _HAS_CACHE_STATS_CMD = True
except ImportError:
    try:
        from handlers_message import handle_cache_stats_command as _h
        _handle_cache_stats_command = _h
        _HAS_CACHE_STATS_CMD = True
    except ImportError:
        pass

register_maintenance_commands = None
start_weekly_diagnostic_task = None
stop_weekly_diagnostic_task = None
stop_auto_vacuum_task = None
_MAINT_CMDS_AVAILABLE = False
_MAINT_CMDS_IMPORT_ERROR = None
_MAINT_REGISTER_NAMES = (
    "register_maintenance_commands", "register", "register_commands",
    "setup_commands", "setup", "register_maintenance", "register_db_maintenance",
)

try:
    import db_maintenance_commands as _maint_mod
    _mod_import_ok = True
except ImportError as _e_mod:
    _mod_import_ok = False
    _MAINT_CMDS_IMPORT_ERROR = str(_e_mod)
    _maint_mod = None

if _mod_import_ok:
    try:
        start_weekly_diagnostic_task = getattr(_maint_mod, "start_weekly_diagnostic_task", None)
    except Exception:
        pass
    try:
        stop_weekly_diagnostic_task = getattr(_maint_mod, "stop_weekly_diagnostic_task", None)
    except Exception:
        pass
    try:
        stop_auto_vacuum_task = getattr(_maint_mod, "stop_auto_vacuum_task", None)
    except Exception:
        pass
    for _name in _MAINT_REGISTER_NAMES:
        _fn = getattr(_maint_mod, _name, None)
        if callable(_fn):
            register_maintenance_commands = _fn
            _MAINT_CMDS_AVAILABLE = True
            break
    if not _MAINT_CMDS_AVAILABLE:
        _MAINT_CMDS_IMPORT_ERROR = "لم أجد دالة register: " + ", ".join(_MAINT_REGISTER_NAMES)

try:
    from handlers.handlers_command import _notify_dev_log
    _DEV_LOG_AVAILABLE = True
except ImportError:
    try:
        from handlers_command import _notify_dev_log
        _DEV_LOG_AVAILABLE = True
    except ImportError:
        async def _notify_dev_log(context, text: str) -> None:
            pass
        _DEV_LOG_AVAILABLE = False

try:
    from handlers.handlers_group_log import register_group_log_handlers
    _GROUP_LOG_AVAILABLE = True
except ImportError as _e:
    register_group_log_handlers = None
    _GROUP_LOG_AVAILABLE = False

try:
    from group_log import init_group_log as _init_group_log
    _GROUP_LOG_INIT_AVAILABLE = True
except ImportError:
    _init_group_log = None
    _GROUP_LOG_INIT_AVAILABLE = False

try:
    from maintenance import maintenance_loop as _maintenance_loop
    _MAINTENANCE_AVAILABLE = True
except ImportError:
    _maintenance_loop = None
    _MAINTENANCE_AVAILABLE = False

from utils import (
    TranslationManager, KeyboardFactory, BackgroundTasks,
    ErrorHandler, setup_webhook, safe_send,
    warmup_all, get_min_publish_interval,
)

from payment_notification_outbox import payment_notification_outbox_loop

import utils as _utils_module

from cache import cache_cleanup_task, user_cache, invalidate_user_cache

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=getattr(logging, LOG_LEVEL, logging.INFO)
)
for _noisy in ("httpx", "httpcore", "telegram.request", "telegram.ext.ExtBot", "aiohttp.access"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

logger = logging.getLogger("relax_bot")

# ═══════════════════════════════════════════════════════════════════
# 🆕 v5.7.22: BG-TASK-STAGGER constants
# ═══════════════════════════════════════════════════════════════════
_BG_TASK_STAGGER_SEC: float = 0.4
_ADMIN_COLLECT_TIMEOUT_SEC: float = 10.0

# 🆕 v5.7.27 PERF-CLEANUP: حُذف _INDEX_RECOMMENDATIONS + _log_index_recommendations()
# نهائياً. السبب: نصف الاقتراحات كان خاطئاً (يشير لأعمدة غير موجودة):
#   - idx_user_penalties_expires ON user_penalties(expires_at) → العمود
#     الصحيح هو `end_time TEXT` (لا يوجد expires_at)
#   - idx_posts_channel_status ON posts(channel_db_id, status, created_at) →
#     العمود الصحيح هو `published INTEGER` (لا يوجد status)
# الاقتراحان الآخران زائدان عن الحاجة:
#   - idx_bot_groups_admin → لا يوجد استعلام WHERE admin_id (الموجود:
#     added_by + chat_id)، و PRIMARY KEY (chat_id, admin_id) يغطيه.
#   - idx_user_channels_user → idx_user_channels_user_banned(user_id, banned)
#     يغطيه بالكامل عبر prefix matching.
# الفهارس الحقيقية مُدارة تلقائياً في database_tables.py (COMMON_INDEXES)
# و database.py (_get_secondary_indexes + _create_indexes_postgres) — لا حاجة
# لتوصيات يدوية قد تُضلّل المستخدم لتنفيذ SQL مكسور.


# ═══════════════════════════════════════════════════════════════════
# 🆕 v5.7.21: EARLY-HEALTH state
# ═══════════════════════════════════════════════════════════════════

_boot_state: Dict[str, Any] = {
    "app": None,
    "webhook_ready": False,
    "port": None,
}

# Admin restart requests use the normal main() shutdown path. The non-zero
# process exit is deferred until all async cleanup has completed.
_ACTIVE_SHUTDOWN_EVENT: Optional[asyncio.Event] = None
_RESTART_REQUESTED = False

# Main shutdown owns detector executor ordering. The __main__ fallback must
# not shut the executor a second time after the application lifecycle ran.
_DETECTOR_SHUTDOWN_MANAGED = False


async def _early_health(request: web.Request) -> web.Response:
    if _is_health_ready():
        return web.Response(text="OK", status=200)
    return web.Response(text="Booting", status=503)


async def _early_catchall(request: web.Request) -> web.Response:
    if request.method != "POST":
        return web.Response(text="OK", status=200)
    try:
        token_suffix = f"/{CONFIG.TOKEN}"
    except Exception:
        token_suffix = None
    if token_suffix and request.path == token_suffix:
        if _boot_state["webhook_ready"] and _boot_state["app"] is not None:
            try:
                return await _utils_module.webhook_handler(request)
            except Exception as _e:
                logger.error("❌ webhook_handler (via catchall): %s", _e, exc_info=True)
                return web.Response(status=500, text="Internal Error")
        logger.debug("boot: 503 for POST %s (webhook not ready)", request.path)
        return web.Response(status=503, text="Booting")
    return web.Response(text="OK", status=200)


async def _start_early_health_server(port: int, max_attempts: int = 20):
    web_app = web.Application()
    web_app.router.add_route('*', '/health', _early_health)
    web_app.router.add_get('/', lambda r: web.Response(text="🌿 Relax Manager"))
    web_app.router.add_route('*', '/{tail:.*}', _early_catchall)

    runner = None
    for attempt in range(1, max_attempts + 1):
        try:
            runner = web.AppRunner(web_app)
            await runner.setup()
            site = web.TCPSite(runner, "0.0.0.0", port)
            await site.start()
            logger.info(
                "🚀 EARLY-HEALTH: listening on :%d (attempt %d/%d) — "
                "Render port locked BEFORE DB/init/handlers",
                port, attempt, max_attempts)
            try:
                runner.site = site
                runner.tcp_site = site
            except Exception:
                pass
            return web_app, runner, site
        except OSError as _e:
            errno_ = getattr(_e, "errno", None)
            msg = str(_e).lower()
            if errno_ == 98 or "address already in use" in msg:
                if runner is not None:
                    try:
                        await runner.cleanup()
                    except Exception:
                        pass
                    runner = None
                if attempt < max_attempts:
                    logger.debug(
                        "EARLY-HEALTH: port %d busy (attempt %d/%d) — retry",
                        port, attempt, max_attempts)
                    await asyncio.sleep(0.5)
                    continue
                logger.error(
                    "❌ EARLY-HEALTH: فشل فتح المنفذ %d بعد %d محاولات — EADDRINUSE",
                    port, max_attempts)
                return None, None, None
            raise
        except Exception as _e:
            logger.error("❌ EARLY-HEALTH: خطأ غير متوقع: %s", _e, exc_info=True)
            return None, None, None
    return None, None, None


# ═══════════════════════════════════════════════════════════════════
# PID / KILL-PREVIOUS
# ═══════════════════════════════════════════════════════════════════
_PID_FILE_PATH = "/tmp/.bot.pid"
_KILL_TIMEOUT_SEC = 5.0
_TELEGRAM_RELEASE_TIMEOUT_SEC = 15.0

# Never point a new deployment at a retired service hostname.
# Provider hostnames are resolved first by _resolve_hostname(); this value is
# only an explicit operator-configured fallback.
_FALLBACK_HOSTNAME = (os.getenv("FALLBACK_HOSTNAME") or "").strip()

logger.info("🔧 v5.7.25 init: _FALLBACK_HOSTNAME=%r", _FALLBACK_HOSTNAME)
logger.info("🔧 v5.7.25 init: RENDER_EXTERNAL_HOSTNAME=%r",
            os.getenv("RENDER_EXTERNAL_HOSTNAME", ""))
logger.info("🔧 v5.7.25 init: RENDER_EXTERNAL_URL=%r",
            os.getenv("RENDER_EXTERNAL_URL", ""))
logger.info("🔧 v5.7.25 init: ALLOW_POLLING=%r",
            os.getenv("ALLOW_POLLING", ""))
# 🆕 v5.7.26 REMOVE-HOTFIX-PUBLISHED-TRUE: hotfix أُزيل — لا حاجة لهذا السجل

def _read_pid_file() -> Optional[int]:
    try:
        if not os.path.exists(_PID_FILE_PATH):
            return None
        with open(_PID_FILE_PATH, "r") as f:
            pid_str = f.read().strip()
            if pid_str:
                return int(pid_str)
    except (IOError, ValueError):
        pass
    return None

def _write_pid_file() -> None:
    try:
        os.makedirs(os.path.dirname(_PID_FILE_PATH), exist_ok=True)
        with open(_PID_FILE_PATH, "w") as f:
            f.write(str(os.getpid()))
        logger.info("📝 PID file written: %d", os.getpid())
    except IOError as e:
        logger.warning("_write_pid_file: %s", e)

def _remove_pid_file() -> None:
    try:
        if os.path.exists(_PID_FILE_PATH):
            if _read_pid_file() == os.getpid():
                os.remove(_PID_FILE_PATH)
                logger.info("🗑️ PID file removed")
    except Exception:
        pass

def _is_process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, OSError):
        return False
    except PermissionError:
        return True

def _pid_is_bot_process(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmdline = f.read().replace(b"\x00", b" ").decode("utf-8", errors="ignore")
        if not cmdline.strip():
            return False
        _has_bot_py = False
        for _part in cmdline.split():
            _base = os.path.basename(_part)
            if _base == "bot.py":
                _has_bot_py = True
                break
        if not _has_bot_py:
            return False
        try:
            _pid_cwd = os.readlink(f"/proc/{pid}/cwd")
            _my_cwd = os.getcwd()
            if os.path.realpath(_pid_cwd) != os.path.realpath(_my_cwd):
                logger.debug(
                    "_pid_is_bot_process(%d): cwd %r != %r — تجاهل",
                    pid, _pid_cwd, _my_cwd,
                )
                return False
        except (IOError, OSError):
            return False
        return True
    except (IOError, PermissionError, OSError):
        return False

def _force_kill_pid(pid: int, force: bool = False) -> bool:
    if pid == os.getpid():
        return False
    sig = signal.SIGKILL if force else signal.SIGTERM
    try:
        os.kill(pid, sig)
        logger.warning("%s → PID %d", "💀 SIGKILL" if force else "🔪 SIGTERM", pid)
        return True
    except ProcessLookupError:
        return True
    except Exception as e:
        logger.warning("_force_kill_pid(%d): %s", pid, e)
        return False

def _find_bot_processes() -> List[int]:
    pids: List[int] = []
    current_pid = os.getpid()
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            pid = int(entry)
            if pid == current_pid:
                continue
            if _pid_is_bot_process(pid):
                pids.append(pid)
    except (IOError, OSError):
        pass
    return pids

async def _force_kill_previous_instance() -> int:
    killed_total = 0
    targets: Set[int] = set()
    old_pid = _read_pid_file()
    if old_pid and old_pid != os.getpid() and _is_process_alive(old_pid):
        if _pid_is_bot_process(old_pid):
            logger.warning("🔪 PID file يشير لنسخة قديمة نشطة: %d", old_pid)
            targets.add(old_pid)
        else:
            logger.warning(
                "⚠️ PID file يشير إلى %d لكنها ليست عملية bot.py في نفس المجلد — تجاهل",
                old_pid,
            )
    other_pids = _find_bot_processes()
    if other_pids:
        logger.warning("🔪 وجدت %d نسخة bot.py إضافية: %s", len(other_pids), other_pids)
        targets.update(other_pids)
    if not targets:
        logger.info("✅ لا نسخ قديمة نشطة — بيئة نظيفة")
        _write_pid_file()
        return 0
    for pid in targets:
        if _force_kill_pid(pid, force=False):
            killed_total += 1
    deadline = time.monotonic() + _KILL_TIMEOUT_SEC
    while time.monotonic() < deadline:
        remaining = [p for p in targets if _is_process_alive(p)]
        if not remaining:
            break
        await asyncio.sleep(0.5)
    still_alive = [p for p in targets if _is_process_alive(p)]
    if still_alive:
        for pid in still_alive:
            _force_kill_pid(pid, force=True)
        await asyncio.sleep(1.0)
    final_alive = [p for p in targets if _is_process_alive(p)]
    if final_alive:
        logger.error("❌ %d عملية حية بعد SIGKILL: %s", len(final_alive), final_alive)
    else:
        logger.info("✅ كل النسخ القديمة انتهت (%d)", killed_total)
    _write_pid_file()
    return killed_total

async def _wait_for_telegram_release(timeout: float = _TELEGRAM_RELEASE_TIMEOUT_SEC) -> bool:
    try:
        import telegram
    except ImportError:
        return True
    token = _get_bot_token()
    if not token:
        return True
    deadline = time.monotonic() + timeout
    bot = telegram.Bot(token=token)
    attempts = 0
    try:
        while time.monotonic() < deadline:
            attempts += 1
            try:
                me = await asyncio.wait_for(bot.get_me(), timeout=5.0)
                logger.info("✅ Telegram API جاهز (@%s) — attempt %d",
                            getattr(me, "username", "?"), attempts)
                return True
            except telegram.error.Conflict:
                logger.debug("⏳ Conflict — انتظار (attempt %d)", attempts)
                await asyncio.sleep(1.0)
            except asyncio.TimeoutError:
                logger.debug("⏳ get_me timeout (attempt %d)", attempts)
                await asyncio.sleep(1.0)
            except Exception as e:
                logger.debug("⏳ get_me failed (%s) — retry", type(e).__name__)
                await asyncio.sleep(1.0)
        logger.warning("⚠️ Telegram لم يتحرر خلال %.0fs — متابعة", timeout)
        return False
    finally:
        try:
            await bot.close()
        except Exception:
            pass

# ═══════════════════════════════════════════════════════════════════
# INIT-RETRY
# ═══════════════════════════════════════════════════════════════════
async def _initialize_with_retry(
    app: Application,
    max_attempts: int = 6,
) -> bool:
    try:
        import telegram as _tg
        _Conflict = _tg.error.Conflict
        _NetworkError = _tg.error.NetworkError
        _TimedOut = _tg.error.TimedOut
        _InvalidToken = _tg.error.InvalidToken
        _Unauthorized = _tg.error.Unauthorized
    except Exception:
        class _FakeTGError(Exception):
            pass
        _Conflict = _NetworkError = _TimedOut = _InvalidToken = _Unauthorized = _FakeTGError

    delay = 3.0
    for attempt in range(1, max_attempts + 1):
        try:
            await asyncio.wait_for(app.initialize(), timeout=30.0)
            logger.info("✅ app.initialize() نجح (attempt %d/%d)", attempt, max_attempts)
            return True
        except asyncio.TimeoutError:
            logger.warning(
                "⚠️ INIT TIMEOUT (attempt %d/%d) >30s — retry in %.0fs",
                attempt, max_attempts, delay,
            )
        except _InvalidToken as _e:
            logger.error(
                "❌ INVALID TOKEN — تحقق من BOT_TOKEN: %s",
                str(_e)[:120],
            )
            return False
        except _Unauthorized as _e:
            logger.error(
                "❌ UNAUTHORIZED — BOT_TOKEN ملغى/محظور: %s",
                str(_e)[:120],
            )
            return False
        except _Conflict as _e:
            logger.warning(
                "⚠️ INIT CONFLICT (attempt %d/%d): %s — retry in %.0fs",
                attempt, max_attempts, str(_e)[:120], delay,
            )
            try:
                await app.bot.delete_webhook()
            except Exception:
                pass
        except _NetworkError as _e:
            logger.warning(
                "⚠️ INIT NETWORK (attempt %d/%d): %s — retry in %.0fs",
                attempt, max_attempts, str(_e)[:120], delay,
            )
        except _TimedOut as _e:
            logger.warning(
                "⚠️ INIT TIMED-OUT (attempt %d/%d): %s — retry in %.0fs",
                attempt, max_attempts, str(_e)[:120], delay,
            )
        except Exception as _e:
            logger.warning(
                "⚠️ INIT UNEXPECTED (attempt %d/%d): %s: %s — retry in %.0fs",
                attempt, max_attempts, type(_e).__name__, str(_e)[:120], delay,
            )

        if attempt < max_attempts:
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise
            delay = min(delay * 1.5, 30.0)

    logger.error("❌ app.initialize() فشل بعد %d محاولات — الخروج", max_attempts)
    return False

# ═══════════════════════════════════════════════════════════════════
# SLEEP-PROBE
# ═══════════════════════════════════════════════════════════════════
_sleep_probe_available = False
try:
    from sleep_probe import auto_install as _sp_auto_install, is_installed as _sp_is_installed
    _sleep_probe_available = True
    try:
        _sp_activated = _sp_auto_install()
        if _sp_activated:
            logger.info("✅ sleep_probe: مُفعَّل")
    except Exception as _sp_install_e:
        logger.warning("⚠️ sleep_probe install: %s", _sp_install_e)
except ImportError:
    pass
except Exception as _sp_import_e:
    logger.warning("⚠️ sleep_probe import: %s", _sp_import_e)

def _log_db_diagnostics_status() -> None:
    if not _DB_DIAG_AVAILABLE:
        logger.info("ℹ️ db_diagnostics: غير متاح — %s", _DB_DIAG_IMPORT_ERROR or "missing")
        return
    if _MARK_PROCESS_START_FN is not None:
        logger.info("✅ db_diagnostics: v%s متاح", _DB_DIAG_VERSION)
    else:
        logger.warning("⚠️ db_diagnostics: v%s محمّل بلا mark_process_start", _DB_DIAG_VERSION)
    if _AUTOTUNE_AVAILABLE:
        logger.info("⚙️ auto-tuning: ✅ متاح")
    if _DB_ERRORS_AVAILABLE:
        logger.info("🔴 db_errors: ✅ متاح (diagnose_with_errors + diagnose_findings_only)")
    else:
        logger.info("ℹ️ db_errors: غير متاح (v7.3.0 مطلوب)")

_NOTIFY_SHUTDOWN_TIMEOUT = 5.0
_BG_TASKS_SHUTDOWN_TIMEOUT = 10.0
_WATCHER_INTERVAL = 30.0
_WATCHER_HEALTH_TIMEOUT = 5.0
_WATCHER_MAX_PROBE_FAILURES = 3
_REMOVED_CHANNELS_GRACE_DAYS = 30
_PM_INITIAL_DELAY_SEC = 120.0
_PM_IDLE_TX_ERROR_THRESHOLD = 3
_PM_UTIL_WARN_PCT = 80.0
_PM_UTIL_CRITICAL_PCT = 95.0

_PAYMENT_AMOUNT_EPSILON = 0.01
_DIAG_INCOMING = os.getenv("DIAG_INCOMING", "0").strip().lower() in ("1", "true", "yes", "on", "enabled")
_KEEP_ALIVE_INTERVAL_SEC = 180.0
_KEEP_ALIVE_INITIAL_DELAY = 30.0
_TG_WARMUP_TIMEOUT = 10.0
_PM_QUERY_TTL = 290.0
_pm_last_query_ts = 0.0
_pm_last_query_result: Optional[Dict[str, Any]] = None
_GIL_LAG_MONITOR_TASK: Optional[asyncio.Task] = None
_GIL_LAG_SAMPLES_MAX = 300
_GIL_LAG_HISTORY_WINDOW_SEC = 60.0
_GIL_LAG_WARN_MS = 1000.0
_GIL_LAG_ALERT_INTERVAL_SEC = 30.0
_GIL_LAG_BLOCKED_CUMULATIVE_WARN_MS = 5000.0
_HANDLER_SLOW_WARN_MS = 3000.0
_HANDLER_INFO_MS = 1500.0

_ADMIN_GUARD_WARNED = False

_ACTIVE_HANDLER: Dict[str, Any] = {"name": None, "start": 0.0, "chat_id": None}

_GROUP_CHAT_FILTER = filters.ChatType.GROUP | filters.ChatType.SUPERGROUP

_TG_TOKEN_RE = re.compile(r"^\d{8,10}:[A-Za-z0-9_-]{35}$")

_ADMIN_COLLECT_MAX_ATTEMPTS = 3
_ADMIN_COLLECT_RETRY_DELAY_SEC = 2.0

def _amounts_match(expected: Any, actual: Any) -> bool:
    try:
        e = float(expected or 0)
        a = float(actual or 0)
    except (TypeError, ValueError):
        return False
    return abs(e - a) < _PAYMENT_AMOUNT_EPSILON

_NOTIFY_TASKS: Set[asyncio.Task] = set()

_BOT_METRICS: Dict[str, Any] = {
    "posts_success": 0, "posts_failed": 0, "commands_total": 0,
    "pings_total": 0, "ping_min_ms": None, "ping_max_ms": None,
    "ping_sum_ms": 0, "started_at": time.monotonic(),
}

def record_bot_metric(key: str, value: Any = 1) -> None:
    try:
        cur = _BOT_METRICS.get(key)
        if isinstance(cur, int) and isinstance(value, int):
            _BOT_METRICS[key] = cur + value
        else:
            _BOT_METRICS[key] = value
    except Exception:
        pass


async def _weekly_perf_report(bot) -> None:
    """v5.7.37: Weekly performance report to developer."""
    import time as _time
    while True:
        await asyncio.sleep(7 * 24 * 3600)
        try:
            dev_id = int(getattr(CONFIG, "PRIMARY_OWNER_ID", 0) or 0)
            if not dev_id:
                continue
            uptime_s = int(_time.monotonic() - _BOT_METRICS.get("started_at", _time.monotonic()))
            uptime_d = uptime_s // 86400
            uptime_h = (uptime_s % 86400) // 3600
            posts_ok = _BOT_METRICS.get("posts_success", 0)
            posts_fail = _BOT_METRICS.get("posts_failed", 0)
            cmds = _BOT_METRICS.get("commands_total", 0)
            pings = _BOT_METRICS.get("pings_total", 0)
            ping_min = _BOT_METRICS.get("ping_min_ms", "?")
            ping_max = _BOT_METRICS.get("ping_max_ms", "?")
            ping_avg = (_BOT_METRICS.get("ping_sum_ms", 0) / pings) if pings else 0
            report = (
                "📊 <b>Weekly Performance Report</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"⏱ Uptime: <b>{uptime_d}d {uptime_h}h</b>\n"
                f"✅ Posts OK: <b>{posts_ok}</b>\n"
                f"❌ Posts Fail: <b>{posts_fail}</b>\n"
                f"⏱ Commands: <b>{cmds}</b>\n"
                f"📏 Pings: <b>{pings}</b> (avg={ping_avg:.0f}ms)\n"
                f"   min=<b>{ping_min}ms</b> max=<b>{ping_max}ms</b>"
            )
            try:
                await safe_send(bot, dev_id, report, parse_mode='HTML')
                logger.info("weekly report sent to dev %d", dev_id)
            except Exception as e:
                logger.warning("weekly report send: %s", e)
        except Exception as e:
            logger.error("weekly report loop: %s", e, exc_info=True)

def _wrap_handler_with_timing(handler: Callable, name: str) -> Callable:
    if not callable(handler):
        return handler

    @functools.wraps(handler)
    async def _timed(update, context):
        _prev = _ACTIVE_HANDLER.copy()
        _ACTIVE_HANDLER["name"] = name
        _ACTIVE_HANDLER["start"] = time.monotonic()
        try:
            _ACTIVE_HANDLER["chat_id"] = (
                update.effective_chat.id if getattr(update, "effective_chat", None) else None
            )
        except Exception:
            _ACTIVE_HANDLER["chat_id"] = None
        t0 = time.monotonic()
        try:
            return await handler(update, context)
        finally:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            try:
                if elapsed_ms >= _HANDLER_INFO_MS:
                    logger.info("⏱️ handler %s: %.0fms | chat=%s",
                                name, elapsed_ms, _ACTIVE_HANDLER.get("chat_id"))
                if elapsed_ms >= _HANDLER_SLOW_WARN_MS:
                    _stack_hint = ""
                    try:
                        _frames = traceback.extract_stack()
                        _relevant = [
                            f"  {f.filename.split('/')[-1]}:{f.lineno} in {f.name}"
                            for f in _frames[-6:]
                            if "handlers_message" in f.filename or "handlers/" in f.filename
                        ]
                        if _relevant:
                            _stack_hint = "\n" + "\n".join(_relevant)
                    except Exception:
                        pass
                    logger.warning("🐌 SLOW handler: %s took %.0fms | chat=%s%s",
                                   name, elapsed_ms, _ACTIVE_HANDLER.get("chat_id"), _stack_hint)
            except Exception:
                pass
            _ACTIVE_HANDLER.update(_prev)
    return _timed

async def _gil_lag_monitor() -> None:
    logger.info("🔍 GIL-MONITOR: warn=%.0fms, cooldown=%.0fs",
                _GIL_LAG_WARN_MS, _GIL_LAG_ALERT_INTERVAL_SEC)
    history: List[Tuple[float, float]] = []
    last_alert_ts = 0.0
    cumulative_blocked_ms = 0.0
    try:
        import psutil as _psu_t
        _proc = _psu_t.Process()
    except Exception:
        _proc = None
    while True:
        try:
            t0 = time.monotonic()
            await asyncio.sleep(0.1)
            now = time.monotonic()
            elapsed = now - t0
            lag_ms = max(0.0, (elapsed - 0.1) * 1000.0)
            history.append((now, lag_ms))
            cutoff = now - _GIL_LAG_HISTORY_WINDOW_SEC
            history = [(ts, l) for (ts, l) in history if ts >= cutoff]
            if len(history) > _GIL_LAG_SAMPLES_MAX:
                history = history[-_GIL_LAG_SAMPLES_MAX:]
            if lag_ms > _GIL_LAG_WARN_MS:
                cumulative_blocked_ms += lag_ms
            if (lag_ms > _GIL_LAG_WARN_MS and (now - last_alert_ts) >= _GIL_LAG_ALERT_INTERVAL_SEC):
                last_alert_ts = now
                lags = sorted(l for (_, l) in history)
                n = len(lags)
                if n:
                    p50 = lags[n // 2]
                    p90 = lags[min(int(n * 0.9), n - 1)]
                    p99 = lags[min(int(n * 0.99), n - 1)]
                    maxv = lags[-1]
                else:
                    p50 = p90 = p99 = maxv = 0.0
                active_name = _ACTIVE_HANDLER.get("name") or "none"
                active_elapsed = (now - _ACTIVE_HANDLER["start"]) if _ACTIVE_HANDLER.get("name") else 0.0
                active_chat = _ACTIVE_HANDLER.get("chat_id")
                _mem_mb = 0.0
                try:
                    if _proc is not None:
                        _mem_mb = _proc.memory_info().rss / (1024 * 1024)
                except Exception:
                    pass
                _task_count = 0
                try:
                    _task_count = len(asyncio.all_tasks())
                except Exception:
                    pass
                try:
                    import gc as _gc_t
                    _gc_raw = _gc_t.get_count()
                    _gc_count = _gc_raw[0] if isinstance(_gc_raw, tuple) else int(_gc_raw)
                except Exception:
                    _gc_count = 0
                logger.warning(
                    "🔴 GIL-MONITOR: lag=%.0fms | p50=%.0f p90=%.0f p99=%.0f max=%.0f | "
                    "active=%s (%.1fs, chat=%s) | mem=%.0fMB tasks=%d gc=%d | cum=%.0fms/%.0fs",
                    lag_ms, p50, p90, p99, maxv,
                    active_name, active_elapsed, active_chat or "-",
                    _mem_mb, _task_count, _gc_count,
                    cumulative_blocked_ms, _GIL_LAG_HISTORY_WINDOW_SEC,
                )
                if cumulative_blocked_ms > _GIL_LAG_BLOCKED_CUMULATIVE_WARN_MS:
                    logger.error(
                        "🚨 GIL-MONITOR: تراكم %.0fms خلال %.0fs",
                        cumulative_blocked_ms, _GIL_LAG_HISTORY_WINDOW_SEC,
                    )
                    cumulative_blocked_ms = 0.0
        except asyncio.CancelledError:
            raise
        except Exception as _e:
            logger.debug("GIL-MONITOR error: %s", _e)

def _spawn_gil_lag_monitor() -> Optional[asyncio.Task]:
    global _GIL_LAG_MONITOR_TASK
    if _GIL_LAG_MONITOR_TASK is not None and not _GIL_LAG_MONITOR_TASK.done():
        return _GIL_LAG_MONITOR_TASK
    try:
        _GIL_LAG_MONITOR_TASK = asyncio.create_task(_gil_lag_monitor(), name="gil-lag-monitor")
        return _GIL_LAG_MONITOR_TASK
    except Exception as _e:
        logger.warning("⚠️ فشل بدء GIL-MONITOR: %s", _e)
        return None

def _build_http_request_pools():
    if not _HAS_HTTPX_REQUEST or HTTPXRequest is None:
        return None, None
    try:
        req_pool = HTTPXRequest(
            connection_pool_size=32, connect_timeout=15.0,
            read_timeout=20.0, write_timeout=20.0, pool_timeout=10.0,
        )
        upd_pool = HTTPXRequest(
            connection_pool_size=8, connect_timeout=15.0,
            read_timeout=65.0, write_timeout=30.0, pool_timeout=20.0,
        )
        logger.info("🚀 HTTPXRequest pools: req=32(read=20s) upd=8(read=65s, pool=20s)")
        return req_pool, upd_pool
    except TypeError:
        try:
            req_pool = HTTPXRequest(connection_pool_size=32)
            upd_pool = HTTPXRequest(connection_pool_size=8)
            logger.warning("⚠️ pools: fallback PTB-compat (تقليل المعاملات)")
            return req_pool, upd_pool
        except Exception:
            return None, None
    except Exception:
        return None, None

async def _warmup_telegram_api(app: Application) -> bool:
    try:
        me = await asyncio.wait_for(app.bot.get_me(), timeout=_TG_WARMUP_TIMEOUT)
        if me is not None:
            logger.info("✅ Telegram API: اتصال مُهيَّأ — @%s",
                        getattr(me, "username", "?"))
            return True
        return False
    except asyncio.TimeoutError:
        logger.warning("⚠️ Telegram API warmup: timeout")
        return False
    except Exception as _e:
        logger.warning("⚠️ Telegram API warmup: %s", _e)
        return False

def _log_spam_detector_status() -> None:
    if _SPAM_DETECTOR_AVAILABLE:
        logger.info("🛡️ Spam Detector: ✅ محمّل (%s, %d layers)",
                    _SPAM_DETECTOR_VERSION, _SPAM_DETECTOR_LAYERS_COUNT)
    else:
        logger.warning("⚠️ Spam Detector: ❌ %s", _SPAM_DETECTOR_IMPORT_ERROR)

def _log_security_bridge_status() -> None:
    if _SECURITY_BRIDGE_AVAILABLE:
        logger.info("🌉 Security Bridge: ✅ محمّل")
    else:
        logger.warning("⚠️ Security Bridge: غير متاح — %s", _SB_IMPORT_ERROR)

def _log_perf_tuning_status() -> None:
    try:
        _max_ch = getattr(CONFIG, "MAX_CHANNELS_PER_CYCLE", "?")
        logger.info("⚡ PERF Tuning: MAX_CHANNELS=%s | HTTPX_POOL=%s",
                    _max_ch, "32/8" if _HAS_HTTPX_REQUEST else "default")
    except Exception as _e:
        logger.debug("_log_perf_tuning_status: %s", _e)

try:
    from database import ANALYTICS_MIXIN_AVAILABLE
    if not ANALYTICS_MIXIN_AVAILABLE:
        logger.warning("⚠️ AnalyticsMixin مفقود")
except Exception:
    ANALYTICS_MIXIN_AVAILABLE = False

try:
    from database import (
        CHANNELS_POSTS_MIXIN_AVAILABLE, SUBSCRIPTIONS_MIXIN_AVAILABLE,
        GROUPS_MIXIN_AVAILABLE, TICKETS_MIXIN_AVAILABLE,
        CONTESTS_MIXIN_AVAILABLE, STATS_MIXIN_AVAILABLE,
        SETTINGS_MIXIN_AVAILABLE, POINTS_MIXIN_AVAILABLE,
        BACKUP_MIXIN_AVAILABLE, REMINDERS_MIXIN_AVAILABLE,
    )
    _missing = [
        k for k, v in {
            "channels_posts": CHANNELS_POSTS_MIXIN_AVAILABLE,
            "subscriptions": SUBSCRIPTIONS_MIXIN_AVAILABLE,
            "groups": GROUPS_MIXIN_AVAILABLE, "tickets": TICKETS_MIXIN_AVAILABLE,
            "contests": CONTESTS_MIXIN_AVAILABLE, "stats": STATS_MIXIN_AVAILABLE,
            "settings": SETTINGS_MIXIN_AVAILABLE, "points": POINTS_MIXIN_AVAILABLE,
            "backup": BACKUP_MIXIN_AVAILABLE, "reminders": REMINDERS_MIXIN_AVAILABLE,
            "analytics": ANALYTICS_MIXIN_AVAILABLE,
        }.items() if not v
    ]
    if _missing:
        logger.warning("⚠️ Mixins مفقودة: %s", _missing)
    else:
        logger.info("✅ كل الـ 11 Mixins محمّلة")
except Exception:
    pass

if _MAINTENANCE_AVAILABLE:
    logger.info("✅ maintenance محمّل")
if _DEV_LOG_AVAILABLE:
    logger.info("✅ _notify_dev_log متاح")
if _MEMBERSHIP_AVAILABLE:
    logger.info("✅ MembershipHandler متاح")
if _ADMIN_LOGS_CLEANUP_AVAILABLE:
    logger.info("✅ admin_logs cleanup متاح")
if _CH_DELETE_AVAILABLE:
    logger.info("✅ handlers_channels_delete متاح")
if _MAINT_CMDS_AVAILABLE:
    logger.info("✅ db_maintenance_commands متاح")
if _ANALYTICS_REGISTER_AVAILABLE:
    logger.info("✅ handlers_analytics.register_handlers متاح")

_log_spam_detector_status()
_log_security_bridge_status()
_log_db_diagnostics_status()
_log_perf_tuning_status()

# ═══════════════════════════════════════════════════════════════════
# periodic_cleanup_task — instance-bound
# ═══════════════════════════════════════════════════════════════════
_periodic_cleanup_callable: Optional[Callable] = None
try:
    import inspect as _inspect_pc
    _pc_fn = getattr(GroupRateLimiterManager, "periodic_cleanup_task", None)
    if _pc_fn is None:
        logger.warning("⚠️ periodic_cleanup_task غير موجود")
    else:
        _pc_sig = None
        try:
            _pc_sig = _inspect_pc.signature(_pc_fn)
        except (ValueError, TypeError):
            pass
        if _pc_sig is not None and 'self' in _pc_sig.parameters:
            try:
                _pc_mgr = GroupRateLimiterManager()
                _periodic_cleanup_callable = _pc_mgr.periodic_cleanup_task
                logger.info("✅ periodic_cleanup: bound via instance")
            except Exception as _pce:
                logger.warning("⚠️ periodic_cleanup: cannot instantiate — %s", _pce)
        else:
            _periodic_cleanup_callable = _pc_fn
            logger.info("✅ periodic_cleanup: static/classmethod")
except Exception as _pce:
    logger.warning("⚠️ periodic_cleanup inspect: %s", _pce)

ALLOWED_UPDATES = [
    "message", "edited_message", "callback_query", "chat_join_request",
    "pre_checkout_query", "chat_member", "my_chat_member",
]
_GROUP_LOG_INSTANCE = None

PUBLIC_COMMANDS = [
    ("start", "🏠 القائمة الرئيسية"),
    ("help", "📚 المساعدة"),
    ("trial", "🎁 تجربة مجانية"),
    ("subscribe", "💎 اشتراك"),
    ("support", "📞 دعم فني"),
    ("language", "🌐 اللغة"),
    ("developer", "👨‍💻 المطور"),
    ("contests", "🏆 المسابقات"),
    ("replies", "💬 الردود التلقائية"),
    ("gift_plans", "🎁 خطط الهدايا"),
    ("redeem_gift", "🎟️ استرداد كود هدية"),
    ("mood", "🎭 تحليل المشاعر"),
    ("channels", "📡 قنواتي"),
    ("posts", "📋 منشوراتي"),
    ("auto_publish", "📤 تبديل النشر"),
    ("auto_recycle", "♻️ تبديل التدوير"),
]

ADMIN_COMMANDS = [
    ("stats", "📊 الإحصائيات"),
    ("admin", "👑 لوحة الأدمن"),
    ("ping", "🏓 قياس الكمون"),
    ("restart", "🔄 إعادة تشغيل البوت"),
    ("posts_stats", "📊 إحصائيات النشر"),
    ("versions", "📦 الإصدارات"),
    ("grant", "🎁 منح اشتراك"),
    ("add_admin", "👑 إضافة مشرف"),
    ("remove_admin", "🗑️ إزالة مشرف"),
    ("broadcast", "📨 بث جماعي"),
    ("set_min_interval", "⏱️ تعيين الفاصل"),
    ("set_force", "🔒 اشتراك إجباري"),
    ("set_update_ch", "📢 قناة التحديثات"),
    ("set_log_ch", "📋 قناة السجلات"),
    ("export_replies", "📤 تصدير الردود"),
    ("import_replies", "📥 استيراد الردود"),
    ("backup", "💾 نسخ احتياطي"),
    ("restore", "🔄 عرض النسخ"),
    ("db_diag", "🔬 تشخيص DB"),
    ("db_diag_quick", "🔬 تقرير مختصر"),
    ("db_vacuum", "🧹 تنظيف DB"),
    ("db_maintenance", "🧹 صيانة DB"),
    ("db_weekly", "📅 التقرير الأسبوعي"),
    ("db_tune", "⚙️ ضبط autovacuum"),
    ("autotune", "⚙️ ضبط autovacuum"),
    ("db_errors", "🔴 كشف الأخطاء الشامل"),
    ("db_full_check", "🔍 تشخيص كامل + أخطاء"),
    ("autoblocked", "🚫 المحجوبة تلقائياً"),
    ("db_idle", "🔍 idle-in-transaction"),
    ("cache_stats", "📊 إحصائيات الكاش"),
    ("analytics", "📊 التحليلات"),
    ("analytics_reset", "🗑️ إبطال كاش"),
    ("fullhealth", "🏥 التشخيص الشامل"),
    ("latency", "🔬 اختبار الكمون"),
    ("databases", "🗂️ قواعد البيانات"),
    ("files", "📂 ملفات المشروع"),
    ("audit", "🔍 فحص شامل"),
    ("audit_full", "🔍 فحص مفصل"),
    ("audit_critical", "🔴 فحص CRITICAL"),
]

GROUP_COMMANDS = [
    ("syncgroup", "🔗 تفعيل"),
    ("security", "🛡️ الأمان"),
    ("panel", "📋 اللوحة"),
    ("lock", "🔒 قفل"),
    ("unlock", "🔓 فتح"),
    ("ban", "🚫 حظر"),
    ("mute", "🔇 كتم"),
    ("warn", "⚠️ تحذير"),
    ("kick", "👢 طرد"),
    ("restrict", "🔒 تقييد"),
    ("unban", "🔓 إلغاء حظر"),
    ("pin", "📌 تثبيت"),
]

# ═══════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════

_detector_shutdown_task = None
_db_pool_shutdown_task = None


async def _shutdown_detector_tasks(timeout: float = 3.0) -> bool:
    global _detector_shutdown_task
    if not _SPAM_DETECTOR_AVAILABLE or _detectors_module is None:
        return True

    if _detector_shutdown_task is not None:
        task = _detector_shutdown_task
        done, pending = await asyncio.wait(
            {task}, timeout=max(0.1, float(timeout) + 0.5)
        )
        if pending:
            logger.error("Detector executor shutdown remains active")
            return False
        _detector_shutdown_task = None
        try:
            result = task.result()
        except asyncio.CancelledError:
            return False
        except Exception as error:
            logger.error("Detector executor shutdown failed: %s", error)
            return False
        if result is False:
            logger.error("Detector executor shutdown did not confirm completion")
            return False
        return True

    shutdown_fn = (
        _shutdown_default_executor_fn
        if _DETECTORS_HAS_SHUTDOWN_HELPER
        else _shutdown_detector_pool_fn
    )
    if not callable(shutdown_fn):
        return True

    try:
        if shutdown_fn is _shutdown_default_executor_fn:
            try:
                result = shutdown_fn(asyncio.get_running_loop(), timeout=timeout)
            except TypeError:
                result = shutdown_fn(timeout=timeout)
        else:
            result = shutdown_fn()
    except Exception as error:
        logger.error("Detector executor shutdown invocation failed: %s", error)
        return False

    if not asyncio.iscoroutine(result) and not hasattr(result, "__await__"):
        return result is not False

    _detector_shutdown_task = asyncio.ensure_future(result)
    done, pending = await asyncio.wait(
        {_detector_shutdown_task}, timeout=max(0.1, float(timeout) + 0.5)
    )
    if pending:
        logger.error(
            "Detector executor shutdown timed out; task retained for drain"
        )
        return False
    task = _detector_shutdown_task
    _detector_shutdown_task = None
    try:
        result = task.result()
    except asyncio.CancelledError:
        return False
    except Exception as error:
        logger.error("Detector executor shutdown failed: %s", error)
        return False
    if result is False:
        logger.error("Detector executor shutdown did not confirm completion")
        return False
    return True


async def _shutdown_db_pool_if_dependencies_stopped(
    dependencies_stopped: bool, timeout: float = 5.0
) -> bool:
    """Close the DB pool only after every DB-dependent task has drained."""
    if not dependencies_stopped:
        logger.error(
            "Skipping DB pool close: one or more dependent tasks "
            "were not confirmed stopped"
        )
        return False
    return await _shutdown_db_pool(timeout=timeout)


async def _shutdown_db_pool(timeout: float = 5.0) -> bool:
    global _db_pool_shutdown_task
    if _db_pool_shutdown_task is not None:
        task = _db_pool_shutdown_task
        done, pending = await asyncio.wait(
            {task}, timeout=max(0.1, float(timeout))
        )
        if pending:
            logger.error("DB pool close remains active")
            return False
        _db_pool_shutdown_task = None
        try:
            task.result()
        except asyncio.CancelledError:
            return False
        except Exception as error:
            logger.error("DB pool close failed: %s", error)
            return False
        return True

    if not hasattr(DB, "close_pool") and not hasattr(DB, "close"):
        return True
    fn_name = "close_pool" if hasattr(DB, "close_pool") else "close"
    fn = getattr(DB, fn_name, None)
    if not callable(fn):
        return True
    try:
        result = fn()
    except Exception as error:
        logger.error("DB.%s() invocation failed: %s", fn_name, error)
        return False
    if asyncio.iscoroutine(result) or hasattr(result, "__await__"):
        _db_pool_shutdown_task = asyncio.ensure_future(result)
        done, pending = await asyncio.wait(
            {_db_pool_shutdown_task}, timeout=max(0.1, float(timeout))
        )
        if pending:
            logger.error("DB.%s() timed out; close task retained", fn_name)
            return False
        task = _db_pool_shutdown_task
        _db_pool_shutdown_task = None
        try:
            task.result()
        except asyncio.CancelledError:
            return False
        except Exception as error:
            logger.error("DB.%s() failed: %s", fn_name, error)
            return False
    logger.info("✅ DB.%s() — pool مغلق", fn_name)
    return True


async def _cancel_and_drain_task(
    task: Optional[asyncio.Task], timeout: float, label: str
) -> bool:
    """Cancel a task and return False while it is still using resources."""
    if task is None or task.done():
        return True
    try:
        task.cancel()
        done, pending = await asyncio.wait(
            {task}, timeout=max(0.1, float(timeout))
        )
    except asyncio.CancelledError:
        raise
    except Exception as error:
        logger.warning("%s shutdown wait failed: %s", label, error)
        return False
    if pending:
        logger.error(
            "%s still active after %.1fs; dependent resources must stay open",
            label, timeout,
        )
        return False
    for completed in done:
        try:
            error = completed.exception()
        except asyncio.CancelledError:
            error = None
        if error is not None:
            logger.warning("%s exited with error during shutdown: %s", label, error)
    return True


# 🆕 v5.7.22: helper داخلي — يقيس كل استدعاء DB.get_admin_list (أو ما شابه)
async def _collect_admin_ids_from_db() -> List[int]:
    _admin_ids: Set[int] = set()
    for method_name in ("get_admin_list", "get_all_admins", "get_admins"):
        if not hasattr(DB, method_name):
            continue
        try:
            result = getattr(DB, method_name)()
            if asyncio.iscoroutine(result):
                result = await result
            if result is None:
                continue
            if isinstance(result, dict):
                result = [result]
            if not result:
                continue
            for a in result:
                uid = a.get("user_id") if isinstance(a, dict) else a
                try:
                    if uid:
                        _admin_ids.add(int(uid))
                except (TypeError, ValueError):
                    continue
            break
        except asyncio.CancelledError:
            raise
        except Exception as _e:
            logger.debug(
                "_collect_admin_ids_from_db: DB.%s failed: %s",
                method_name, _e,
            )
            continue
    return sorted(_admin_ids)


async def _collect_admin_ids() -> List[int]:
    admin_ids: Set[int] = set()
    try:
        owner = int(getattr(CONFIG, "PRIMARY_OWNER_ID", 0) or 0)
        if owner:
            admin_ids.add(owner)
    except (TypeError, ValueError):
        pass
    try:
        for dev in (getattr(CONFIG, "DEVELOPER_IDS", []) or []):
            try:
                d = int(dev)
                if d:
                    admin_ids.add(d)
            except (TypeError, ValueError):
                continue
    except Exception:
        pass
    try:
        db_ids = await asyncio.wait_for(
            _collect_admin_ids_from_db(),
            timeout=_ADMIN_COLLECT_TIMEOUT_SEC,
        )
        if db_ids:
            admin_ids.update(db_ids)
    except asyncio.TimeoutError:
        logger.warning(
            "⏱️ ADMIN-COLLECT-TIMEOUT (>%.0fs) — نستخدم CONFIG فقط (%d)",
            _ADMIN_COLLECT_TIMEOUT_SEC, len(admin_ids),
        )
    except asyncio.CancelledError:
        raise
    except Exception as _e:
        logger.warning(
            "⚠️ _collect_admin_ids_from_db failed: %s: %s — "
            "نستخدم CONFIG فقط (%d)",
            type(_e).__name__, str(_e)[:100], len(admin_ids),
        )
    return sorted(admin_ids)


async def _collect_admin_ids_with_retry(
    max_attempts: int = _ADMIN_COLLECT_MAX_ATTEMPTS,
    delay_sec: float = _ADMIN_COLLECT_RETRY_DELAY_SEC,
) -> Tuple[List[int], bool]:
    last_ids: List[int] = []
    for attempt in range(1, max_attempts + 1):
        try:
            last_ids = await _collect_admin_ids()
        except Exception as _e:
            logger.warning(
                "⚠️ _collect_admin_ids() attempt %d/%d failed: %s: %s",
                attempt, max_attempts, type(_e).__name__, str(_e)[:100],
            )
            last_ids = []
        if last_ids:
            if attempt > 1:
                logger.info(
                    "✅ _collect_admin_ids() نجحت في المحاولة %d/%d (%d أدمن)",
                    attempt, max_attempts, len(last_ids),
                )
            return last_ids, False
        if attempt < max_attempts:
            logger.warning(
                "⚠️ _collect_admin_ids() فارغة (محاولة %d/%d) — retry in %.1fs",
                attempt, max_attempts, delay_sec,
            )
            try:
                await asyncio.sleep(delay_sec)
            except asyncio.CancelledError:
                raise
    logger.critical(
        "🔴 _collect_admin_ids() فارغة بعد %d محاولات — PRIMARY_OWNER_ID و DEVELOPER_IDS فارغة، "
        "ولا توجد سجلات في DB. البوت سيعمل لكن كل الأوامر الإدارية ستُرفض.",
        max_attempts,
    )
    return last_ids, True

def _get_bot_token() -> str:
    env_token = os.getenv("BOT_TOKEN", "").strip()
    if env_token and _TG_TOKEN_RE.match(env_token):
        return env_token
    for attr in ("BOT_TOKEN", "TOKEN", "bot_token", "token"):
        try:
            val = getattr(CONFIG, attr, None)
            if isinstance(val, str):
                val_stripped = val.strip()
                if val_stripped and _TG_TOKEN_RE.match(val_stripped):
                    return val_stripped
        except Exception:
            continue
    if env_token:
        logger.warning("⚠️ BOT_TOKEN لا يطابق الصيغة القياسية — سيُستخدم كما هو")
        return env_token
    for attr in ("BOT_TOKEN", "TOKEN", "bot_token", "token"):
        try:
            val = getattr(CONFIG, attr, None)
            if isinstance(val, str) and val.strip():
                logger.warning("⚠️ CONFIG.%s لا يطابق الصيغة القياسية — سيُستخدم", attr)
                return val.strip()
        except Exception:
            continue
    return ""

def _redact_token(text: str, token: str = None) -> str:
    if not text:
        return text
    if token is None:
        try:
            token = _get_bot_token()
        except Exception:
            return text
    if not token or len(token) < 8:
        return text
    return text.replace(token, "***REDACTED***")

def _safe_url(url: str) -> str:
    return _redact_token(url)

_CRITICAL_COMMANDS = (
    "start", "help_command", "subscribe", "stats", "admin",
    "db_diag", "db_vacuum", "broadcast", "grant", "backup", "restore",
)
_OPTIONAL_COMMANDS = (
    "trial", "support", "developer", "language", "contests",
    "replies_command", "set_min_interval", "gift_plans",
    "redeem_gift", "mood", "set_force", "set_update_ch",
    "set_log_ch", "add_admin", "remove_admin", "export_replies",
    "import_replies", "auto_publish",
    "auto_recycle", "channels", "posts", "syncgroup", "security",
    "panel", "lock", "unlock", "ban", "mute", "warn", "kick",
    "restrict", "unban", "pin",
    "register_hidden_owner", "remove_hidden_owner",
    "add_hidden_admin", "remove_hidden_admin", "list_hidden_admins",
)

def _verify_command_handlers() -> bool:
    missing_critical = [
        n for n in _CRITICAL_COMMANDS
        if not callable(getattr(CommandHandlers, n, None))
    ]
    missing_optional = [
        n for n in _OPTIONAL_COMMANDS
        if not callable(getattr(CommandHandlers, n, None))
    ]
    if missing_critical:
        logger.error("❌ دوال حرجة مفقودة: %s", missing_critical)
        return False
    if missing_optional:
        logger.warning("⚠️ دوال اختيارية مفقودة (لن تُسجَّل أوامرها): %s",
                       missing_optional)
    _total = len(_CRITICAL_COMMANDS) + len(_OPTIONAL_COMMANDS)
    logger.info("✅ %d/%d دالة CommandHandlers موجودة",
                _total - len(missing_optional), _total)
    return True

def _verify_db_config() -> bool:
    try:
        db_type = str(getattr(DB, "DB_TYPE", "unknown")).upper()
        logger.info("✅ DB type (pre-init): %s", db_type)
        if db_type not in ("SQLITE", "POSTGRES", "MYSQL", "UNKNOWN"):
            logger.warning("⚠️ DB type غير معروف: %s — تحقق من الإعدادات", db_type)
        return True
    except Exception as _e:
        logger.warning("⚠️ DB verify (pre-init): %s", _e)
        return True

def _init_group_log_instance(app) -> bool:
    global _GROUP_LOG_INSTANCE
    if _GROUP_LOG_INSTANCE is not None:
        logger.debug("group_log already initialized — skip")
        return True
    if not _GROUP_LOG_INIT_AVAILABLE or not callable(_init_group_log):
        return False
    bot = getattr(app, "bot", None)
    if bot is None:
        return False
    try:
        _GROUP_LOG_INSTANCE = _init_group_log(DB, bot)
        if _GROUP_LOG_INSTANCE is None:
            return False
        _GROUP_LOG_INSTANCE.start()
        return True
    except Exception as e:
        logger.error("❌ GroupLog: %s", e)
        return False

async def _shutdown_group_log() -> bool:
    global _GROUP_LOG_INSTANCE
    instance = _GROUP_LOG_INSTANCE
    if instance is None:
        return True
    try:
        if callable(getattr(instance, "shutdown", None)):
            result = await instance.shutdown(drain_timeout=5.0)
            stopped = result is not False
        elif callable(getattr(instance, "stop", None)):
            instance.stop()
            worker = getattr(instance, "_worker_task", None)
            if worker is None or worker.done():
                stopped = True
            else:
                done, pending = await asyncio.wait({worker}, timeout=5.0)
                stopped = not pending
        else:
            stopped = not bool(getattr(instance, "is_running", False))
        if stopped and _GROUP_LOG_INSTANCE is instance:
            _GROUP_LOG_INSTANCE = None
            logger.info("GroupLog worker shutdown confirmed")
            return True
        logger.error("GroupLog worker remains active; DB close is blocked")
        return False
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("GroupLog shutdown failed")
        return False

async def _shutdown_main_application_and_group_log(
    app, shutdown_group_log, *, app_shutdown_done: bool = False,
    shutdown_detectors=None, dependencies_drained: bool = True,
) -> bool:
    """Stop Telegram, drain logs while networking is available, then close executors.

    In webhook mode the inbox worker is drained by the caller first. In polling
    mode the updater is stopped here as a final guard. Application.stop() waits
    for PTB's update processor and handlers. GroupLog is drained before shutting
    down the default executor because Telegram sends may still need DNS work.
    Application shutdown follows only after all dependencies are confirmed.
    """
    if not app_shutdown_done:
        updater = getattr(app, "updater", None)
        if updater is not None and getattr(updater, "running", False):
            await updater.stop()
        if updater is not None and getattr(updater, "running", False):
            logger.error(
                "Telegram updater remains active; GroupLog shutdown is blocked"
            )
            return False

        if getattr(app, "running", False):
            await app.stop()
        if getattr(app, "running", False):
            logger.error(
                "Telegram Application remains active; GroupLog shutdown is blocked"
            )
            return False

    if not dependencies_drained:
        logger.error(
            "Skipping detector, GroupLog, and Application shutdown finalization "
            "because other DB-dependent tasks remain active"
        )
        return False

    # Detached diagnostic tasks may outlive their Telegram handler timeout.
    # Drain them after Telegram stops, but before GroupLog/default-executor shutdown.
    try:
        from diagnostic_runner import shutdown_diagnostics
        if not await shutdown_diagnostics(timeout=3.0):
            logger.error(
                "Database diagnostics remain active; GroupLog and DB shutdown are blocked"
            )
            return False
    except asyncio.CancelledError:
        raise
    except ImportError:
        # The runner is part of this release; if it cannot be loaded, we cannot
        # prove that detached DB work has stopped, so keep shutdown fail-closed.
        logger.exception(
            "Database diagnostic runner unavailable; GroupLog and DB shutdown are blocked"
        )
        return False
    except Exception:
        logger.exception(
            "Database diagnostic drain failed; GroupLog and DB shutdown are blocked"
        )
        return False

    # GroupLog sends Telegram messages while draining; keep the loop's
    # default executor available for network/DNS work until its queue is empty.
    if not await shutdown_group_log():
        return False

    if shutdown_detectors is not None:
        try:
            detectors_stopped = await shutdown_detectors()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Detector executor shutdown failed")
            return False
        if detectors_stopped is False:
            logger.error(
                "Detector executor remains active; Application and DB shutdown are blocked"
            )
            return False

    if not app_shutdown_done:
        await app.shutdown()
    return True


async def cleanup_admin_logs_periodically() -> None:
    if not _ADMIN_LOGS_CLEANUP_AVAILABLE:
        return
    if not hasattr(DB, "connection"):
        logger.warning("⚠️ DB.connection() غير متاح — إيقاف admin_logs cleanup")
        return
    try:
        await asyncio.sleep(3600)
    except asyncio.CancelledError:
        raise
    while True:
        try:
            db_type = str(getattr(DB, "DB_TYPE", "sqlite")).lower().strip()
            deleted = 0
            _conn_cm = DB.connection()
            if asyncio.iscoroutine(_conn_cm):
                _conn_cm = await _conn_cm
            async with _conn_cm as conn:
                if db_type.startswith("postgres") and _cleanup_admin_logs_pg is not None:
                    deleted = await _cleanup_admin_logs_pg(conn, logger)
                elif db_type in ("mysql", "mariadb") and _cleanup_admin_logs_mysql is not None:
                    deleted = await _cleanup_admin_logs_mysql(conn, logger)
                elif _cleanup_admin_logs_sqlite is not None:
                    deleted = await _cleanup_admin_logs_sqlite(conn, logger)
            if deleted:
                logger.info("✅ admin_logs cleanup: %d صف", deleted)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("❌ cleanup_admin_logs: %s", e)
        try:
            await asyncio.sleep(86400)
        except asyncio.CancelledError:
            raise

async def cleanup_removed_channels_periodically() -> None:
    try:
        await asyncio.sleep(3600)
    except asyncio.CancelledError:
        raise
    while True:
        try:
            deleted = 0
            if hasattr(DB, 'hard_delete_removed_channels_before'):
                cutoff_dt = TimeUtils.utc_now() - timedelta(days=_REMOVED_CHANNELS_GRACE_DAYS)
                deleted = await DB.hard_delete_removed_channels_before(cutoff_dt)
            if deleted:
                logger.info("✅ removed_channels cleanup: %d", deleted)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("❌ cleanup_removed_channels: %s", e)
        try:
            await asyncio.sleep(86400)
        except asyncio.CancelledError:
            raise

async def _validate_invoice_for_payment(user_id: int, payload: str):
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return None, None, None, "invalid_payload"
    invoice_number = data.get('invoice')
    if not invoice_number:
        return None, None, None, "missing_invoice"
    try:
        invoice = await DB.get_invoice(invoice_number)
    except Exception as _e:
        logger.error("DB.get_invoice(%s) failed: %s", invoice_number, _e)
        return None, None, None, "db_error"
    if (not invoice or invoice.get('user_id') != user_id
            or invoice.get('status') != 'pending' or not invoice.get('number')):
        return None, None, None, "invoice_invalid"
    payment_type = data.get('type')
    if payment_type not in ('subscription', 'gift'):
        return None, None, None, "type_invalid"
    plan_id = (data.get('plan_id') if payment_type == 'subscription'
               else data.get('gift_plan_id'))
    if not plan_id:
        return None, None, None, "plan_missing"
    try:
        # Existing invoices retain their purchased terms even if the plan is
        # disabled after invoice issuance. New purchases still use active-only
        # get_plan()/get_gift_plan() selectors in the purchase handlers.
        plan = (
            await DB.get_plan_for_invoice(plan_id)
            if payment_type == 'subscription'
            else await DB.get_gift_plan_for_invoice(plan_id)
        )
    except Exception as _e:
        logger.error("DB.get_plan(%s) failed: %s", plan_id, _e)
        return None, None, None, "db_error"
    if not plan:
        return None, None, None, "plan_missing"
    # A normal subscription payload must never resolve to a gift-only plan.
    # get_gift_plan() already enforces is_gift=1 for gift purchases.
    if payment_type == 'subscription':
        try:
            if int(plan.get('is_gift') or 0) != 0:
                return None, None, None, "plan_mismatch"
        except (TypeError, ValueError):
            return None, None, None, "plan_mismatch"
    try:
        invoice_plan_id = int(invoice.get('plan_id'))
        payload_plan_id = int(plan_id)
        resolved_plan_id = int(plan.get('id'))
    except (TypeError, ValueError):
        return None, None, None, "plan_mismatch"
    if (invoice_plan_id != payload_plan_id
            or resolved_plan_id != payload_plan_id):
        logger.warning(
            "Payment plan mismatch user=%s invoice=%s "
            "invoice_plan=%s payload_plan=%s resolved_plan=%s",
            user_id, invoice_number, invoice_plan_id,
            payload_plan_id, resolved_plan_id,
        )
        return None, None, None, "plan_mismatch"
    return invoice, plan, data, None

async def pre_checkout(update, context):
    query = update.pre_checkout_query
    user_id = query.from_user.id
    invoice, plan, data, err = await _validate_invoice_for_payment(user_id, query.invoice_payload)
    if err == "db_error":
        # Let Telegram answer failures reach the registered ErrorHandler so
        # the durable webhook inbox can retry this update.
        await query.answer(ok=False, error_message="خطأ تقني مؤقت. حاول بعد قليل.")
        return
    if invoice is None or plan is None:
        await query.answer(ok=False, error_message="الفاتورة غير صالحة.")
        return
    try:
        q_currency = getattr(query, 'currency', None)
        invoice_currency = str(invoice.get('currency') or 'XTR')
    except Exception:
        await query.answer(ok=False, error_message="تعذر التحقق من عملة الفاتورة.")
        return
    if invoice_currency != "XTR" or q_currency != invoice_currency:
        await query.answer(ok=False, error_message="العملة غير مدعومة أو لا تطابق الفاتورة.")
        return
    if hasattr(query, 'total_amount'):
        try:
            # The invoice stores the price agreed when it was created.
            # Do not compare against the plan's current price: it may have
            # changed while this already-issued invoice was still pending.
            expected_f = int(invoice.get('amount'))
        except (TypeError, ValueError):
            logger.error(
                "pre_checkout: invoice %s amount غير صالح (%r) — رفض",
                invoice.get('number'), invoice.get('amount'),
            )
            await query.answer(ok=False, error_message="خطأ في مبلغ الفاتورة. تواصل مع الدعم.")
            return
        if expected_f <= 0:
            logger.error(
                "pre_checkout: invoice %s amount غير موجب (%r) — رفض",
                invoice.get('number'), invoice.get('amount'),
            )
            await query.answer(ok=False, error_message="الفاتورة غير صالحة للدفع حالياً.")
            return
        if not _amounts_match(expected_f, query.total_amount):
            await query.answer(ok=False, error_message="المبلغ غير مطابق.")
            return
    # A durable short lease prevents two copies of the same invoice from
    # being approved for payment concurrently. Telegram retries of the same
    # pre-checkout query remain idempotent.
    try:
        checkout_claimed = await DB.claim_invoice_pre_checkout(
            invoice["number"], query.id, ttl_seconds=600
        )
    except Exception:
        logger.exception(
            "pre_checkout: failed to claim invoice=%s",
            invoice.get("number"),
        )
        checkout_claimed = False
    if not checkout_claimed:
        await query.answer(
            ok=False,
            error_message="الفاتورة قيد الدفع بالفعل أو انتهت صلاحيتها. حاول بعد قليل.",
        )
        return

    # Telegram may retry the same query_id; the durable invoice claim is
    # idempotent, so propagate answer failures for inbox retry.
    await query.answer(ok=True)

async def successful_payment(update, context):
    user_id = update.effective_user.id
    payment = update.message.successful_payment
    invoice, plan, data, err = await _validate_invoice_for_payment(user_id, payment.invoice_payload)
    if err == "db_error":
        # A successful charge must remain in the durable inbox until verified.
        raise RuntimeError(
            "Temporary database failure while verifying successful payment; "
            "retry this durable Telegram update"
        )
    if invoice is None or plan is None:
        # A successful-payment update means Telegram has already charged the
        # user. Do not complete it until the invoice and entitlement reconcile.
        try:
            payment_payload = json.loads(payment.invoice_payload)
        except (TypeError, ValueError):
            payment_payload = {}
        if isinstance(payment_payload, dict) and payment_payload.get("invoice"):
            invoice_ref = payment_payload["invoice"]
            try:
                existing = await DB.get_invoice(invoice_ref)
            except Exception as verify_error:
                raise RuntimeError(
                    "Database unavailable while reconciling successful payment"
                ) from verify_error
            if existing and existing.get("user_id") == user_id:
                if existing.get("status") == "paid":
                    payment_id = (
                        getattr(payment, "telegram_payment_charge_id", None)
                        or getattr(payment, "provider_payment_charge_id", None)
                    )
                    if (not payment_id
                            or existing.get("provider_payment_id") != payment_id):
                        raise RuntimeError(
                            "Conflicting successful payment id for already-paid "
                            f"invoice {invoice_ref}"
                        )
                    if payment_payload.get("type") == "gift":
                        try:
                            gift_code = await DB.get_gift_code_for_invoice(
                                invoice_ref
                            )
                        except Exception as code_error:
                            raise RuntimeError(
                                "Database unavailable while recovering paid gift code"
                            ) from code_error
                        if not gift_code:
                            raise RuntimeError(
                                f"Paid gift invoice has no recoverable code: {invoice_ref}"
                            )
                        await DB.enqueue_payment_notification(
                            f"gift:{invoice_ref}", user_id,
                            "🎉 كود الهدية: "
                            f"<code>{_html_escape(str(gift_code))}</code>",
                            "HTML",
                        )
                    else:
                        await DB.enqueue_payment_notification(
                            f"subscription:{invoice_ref}", user_id,
                            "✅ تم تأكيد معالجة فاتورتك بنجاح.",
                        )
                    return
        raise RuntimeError(
            "Successful payment could not yet be reconciled "
            f"(validation={err!r})"
        )
    if not isinstance(data, dict):
        raise RuntimeError("Successful payment payload is not a valid object")
    payment_id = (
        getattr(payment, 'telegram_payment_charge_id', None)
        or getattr(payment, 'provider_payment_charge_id', None)
    )
    if not payment_id:
        raise RuntimeError("Successful payment has no Telegram payment identifier")
    # Revalidate the final successful-payment payload; pre_checkout alone is
    # not sufficient because the final update is the entitlement boundary.
    try:
        paid_currency = getattr(payment, 'currency', None)
        paid_amount = int(getattr(payment, 'total_amount', -1))
        invoice_currency = str(invoice.get('currency') or 'XTR')
        invoice_amount = int(invoice.get('amount'))
    except (TypeError, ValueError):
        paid_currency, paid_amount = None, -1
        invoice_currency, invoice_amount = "XTR", -2
    if paid_currency != invoice_currency or paid_amount != invoice_amount:
        logger.error(
            "successful_payment mismatch user=%s invoice=%s "
            "currency=%r/%r amount=%r/%r",
            user_id, invoice.get('number'), paid_currency,
            invoice_currency, paid_amount, invoice_amount,
        )
        raise RuntimeError(
            "Successful payment currency or amount does not match its invoice"
        )
    plan_name = plan.get('name', 'الخطة')
    if data.get('type') == 'subscription':
        try:
            success = await DB.activate_subscription_with_payment(
                user_id=user_id, invoice_number=invoice['number'],
                payment_id=payment_id, plan_id=plan['id'],
            )
        except Exception:
            success = False
        if success:
            # The success notice is committed atomically with the subscription;
            # the background outbox worker delivers it without blocking the inbox.
            try:
                await invalidate_user_cache(user_id)
            except Exception:
                pass
        else:
            # A failed return can also mean the DB commit succeeded but its
            # acknowledgement was lost. Confirm the invoice before reporting failure.
            current_invoice = None
            try:
                current_invoice = await DB.get_invoice(invoice['number'])
            except Exception as verify_error:
                logger.exception(
                    "Could not confirm subscription payment state invoice=%s",
                    invoice['number'],
                )
                raise RuntimeError(
                    "Database unavailable while confirming subscription payment"
                ) from verify_error
            if (current_invoice
                    and current_invoice.get('status') == 'paid'
                    and current_invoice.get('provider_payment_id') == payment_id):
                # Recovery for a paid invoice created before the outbox was
                # enabled, or an ambiguous acknowledgement after commit.
                await DB.enqueue_payment_notification(
                    f"subscription:{invoice['number']}", user_id,
                    f"✅ تم تفعيل اشتراك {plan_name}!",
                )
            else:
                # Do not complete a paid update while entitlement is unconfirmed.
                raise RuntimeError(
                    "Subscription payment is not yet confirmed as applied "
                    f"for invoice {invoice['number']}"
                )
    elif data.get('type') == 'gift':
        try:
            code = await DB.mark_gift_invoice_paid_and_create_code(
                invoice_number=invoice['number'],
                user_id=user_id,
                payment_id=payment_id,
                plan_id=plan['id'],
            )
        except Exception as _e:
            logger.error(
                "mark_gift_invoice_paid_and_create_code invoice=%s: %s",
                invoice['number'], _e, exc_info=True,
            )
            code = None
        if code:
            # Gift code and its notification intent were committed together.
            logger.info(
                "gift payment and delivery notice committed invoice=%s user=%s",
                invoice['number'], user_id,
            )
        else:
            # A duplicate update is expected to lose the pending->paid claim.
            current = None
            try:
                current = await DB.get_invoice(invoice['number'])
            except Exception as verify_error:
                logger.exception(
                    "Could not confirm gift payment state invoice=%s",
                    invoice['number'],
                )
                raise RuntimeError(
                    "Database unavailable while confirming gift payment"
                ) from verify_error
            if current and current.get('status') == 'paid':
                recovered_code = None
                try:
                    recovered_code = await DB.get_gift_code_for_invoice(
                        invoice['number']
                    )
                except Exception as code_error:
                    logger.exception(
                        "Could not recover gift code invoice=%s",
                        invoice['number'],
                    )
                    raise RuntimeError(
                        "Database unavailable while recovering paid gift code"
                    ) from code_error
                if recovered_code:
                    await DB.enqueue_payment_notification(
                        f"gift:{invoice['number']}", user_id,
                        "🎉 كود الهدية: "
                        f"<code>{_html_escape(str(recovered_code))}</code>",
                        "HTML",
                    )
                else:
                    raise RuntimeError(
                        "Gift invoice is paid but its code is not yet recoverable "
                        f"for invoice {invoice['number']}"
                    )
            else:
                try:
                    await _notify_dev_log(
                        context,
                        f"⚠️ gift invoice processing failed — "
                        f"invoice={invoice['number']} plan={plan['id']} user={user_id}",
                    )
                except Exception:
                    pass
                raise RuntimeError(
                    "Gift payment is not yet confirmed as applied "
                    f"for invoice {invoice['number']}"
                )

async def keep_alive():
    try:
        await asyncio.sleep(_KEEP_ALIVE_INITIAL_DELAY)
    except asyncio.CancelledError:
        raise
    url = (os.getenv("KEEP_ALIVE_URL") or os.getenv("RENDER_EXTERNAL_URL"))
    if not url:
        logger.info("ℹ️ keep_alive: معطّل (لا KEEP_ALIVE_URL / RENDER_EXTERNAL_URL)")
        await asyncio.Event().wait()
        return
    url = url.rstrip('/')
    health_url = f"{url}/health"
    _timeout = aiohttp.ClientTimeout(total=15, connect=5)
    _connector = aiohttp.TCPConnector(limit=2, ttl_dns_cache=300, keepalive_timeout=60)
    logger.info("💓 keep_alive: %s (كل %.0fs)", health_url, _KEEP_ALIVE_INTERVAL_SEC)
    async with aiohttp.ClientSession(timeout=_timeout, connector=_connector) as session:
        while True:
            try:
                await asyncio.sleep(_KEEP_ALIVE_INTERVAL_SEC)
                async with session.get(health_url) as response:
                    await response.read()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

# FIX-POOL-MONITOR-OBSERVABILITY: distinguish fresh, stale and unavailable readings.
async def _fetch_pg_activity_cached() -> Dict[str, Any]:
    global _pm_last_query_ts, _pm_last_query_result
    now = time.monotonic()
    age = max(0.0, now - _pm_last_query_ts) if _pm_last_query_result is not None else None
    if _pm_last_query_result is not None and age is not None and age < _PM_QUERY_TTL:
        return {**_pm_last_query_result, "_status": "VALID", "_age_sec": age}
    try:
        row = await DB.fetchone(
            "SELECT count(*) AS total, "
            "count(*) FILTER (WHERE state = 'idle in transaction') AS idle_in_tx "
            "FROM pg_stat_activity WHERE backend_type = 'client backend'"
        )
        data = row if isinstance(row, dict) else (dict(row) if row else {})
        if "total" not in data or data.get("total") is None:
            raise RuntimeError("pg_stat_activity returned no total")
        normalized = {
            "total": int(data["total"]),
            "idle_in_tx": int(data.get("idle_in_tx") or 0),
        }
        _pm_last_query_ts = time.monotonic()
        _pm_last_query_result = normalized
        return {**normalized, "_status": "VALID", "_age_sec": 0.0}
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if _pm_last_query_result is not None:
            stale_age = max(0.0, time.monotonic() - _pm_last_query_ts)
            logger.warning(
                "pool monitor STALE: last successful sample age=%.0fs; query failed: %s",
                stale_age, str(exc)[:160],
            )
            return {**_pm_last_query_result, "_status": "STALE", "_age_sec": stale_age}
        logger.error("pool monitor UNKNOWN: no successful sample; query failed: %s", str(exc)[:160])
        return {"_status": "UNKNOWN", "_age_sec": None}



# FIX-POOL-MONITOR-OBSERVABILITY: never report failed readings as zero utilization.
async def pool_health_monitor() -> None:
    # Preserve v9738 distinction between local pool capacity and server capacity.
    try:
        # Prefer the effective pool limit after DB_POOL_HEADROOM is applied.
        _pool_max = int(getattr(DB, "_max_connections", 0) or 0)
        if _pool_max <= 0:
            _pool_max = int(os.getenv("DB_POOL_SIZE", "20"))
        if _pool_max <= 0:
            _pool_max = 20
    except (TypeError, ValueError):
        _pool_max = 20
    try:
        _max_conn = int(os.getenv("PG_MAX_CONNECTIONS", "20"))
        if _max_conn <= 0:
            _max_conn = 20
    except (TypeError, ValueError):
        _max_conn = 20
    _srv_max_resolved = False
    _warned_pool_vs_server = False
    try:
        await asyncio.sleep(_PM_INITIAL_DELAY_SEC)
    except asyncio.CancelledError:
        raise
    while True:
        try:
            db_type = str(getattr(DB, "DB_TYPE", "sqlite")).lower().strip()
            if not db_type.startswith("postgres"):
                await asyncio.sleep(1800)
                continue
            if not _srv_max_resolved:
                try:
                    _row = await DB.fetchone(
                        "SELECT setting::int AS v FROM pg_settings WHERE name = 'max_connections'"
                    )
                    _d = _row if isinstance(_row, dict) else (dict(_row) if _row else {})
                    _srv = int(_d.get("v") or 0)
                    if _srv > 0:
                        _max_conn = _srv
                        _srv_max_resolved = True
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("pool monitor: server max_connections unavailable; using configured fallback: %s", str(exc)[:120])
            data = await _fetch_pg_activity_cached()
            status = str(data.get("_status") or "UNKNOWN")
            if status == "UNKNOWN":
                logger.error("pool UNKNOWN: PostgreSQL connection sample unavailable; utilization not calculated")
            else:
                total = int(data["total"])
                idle_in_tx = int(data.get("idle_in_tx") or 0)
                util_pct = (total / _max_conn * 100) if _max_conn > 0 else 0.0
                if not _warned_pool_vs_server and _pool_max >= _max_conn:
                    _warned_pool_vs_server = True
                    logger.warning(
                        "pool: DB_POOL_SIZE=%d >= server connection limit %d; pool may consume server capacity",
                        _pool_max, _max_conn,
                    )
                if status == "STALE":
                    logger.warning(
                        "pool STALE: last_success_age=%.0fs total=%d/%d (server) pool_max=%d; not a live health result",
                        float(data.get("_age_sec") or 0), total, _max_conn, _pool_max,
                    )
                elif idle_in_tx >= _PM_IDLE_TX_ERROR_THRESHOLD or util_pct >= _PM_UTIL_CRITICAL_PCT:
                    logger.error(
                        "🔴 pool CRITICAL: total=%d/%d (server) pool_max=%d idle_tx=%d util=%.0f%%",
                        total, _max_conn, _pool_max, idle_in_tx, util_pct,
                    )
                elif util_pct >= _PM_UTIL_WARN_PCT:
                    logger.warning(
                        "⚠️ pool DIAG: total=%d/%d (server) pool_max=%d util=%.0f%%",
                        total, _max_conn, _pool_max, util_pct,
                    )
                else:
                    logger.info(
                        "🟢 pool HEALTH: total=%d/%d (server) pool_max=%d util=%.0f%%",
                        total, _max_conn, _pool_max, util_pct,
                    )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("pool monitor cycle failed")
        try:
            await asyncio.sleep(300)
        except asyncio.CancelledError:
            raise



# 🆕 v7.9.19 PERF-MV-REFRESH: تحديث mv_active_user_limits بشكل دوري.
#
# المشكلة: MV mv_active_user_limits (database.py:2985) تُقرأ في كل دورة
# نشر تلقائي (CHANNELS_TO_PUBLISH_SQL_PG في database_refactor_mixin.py:295)
# لكنها لا تُحدَّث تلقائياً. النتيجة: بيانات قديمة + Seq Scan عند الـ
# refresh اليدوي. الاستعلام #7 في /slow_queries (5.4s) سببه MV غير محدّثة
# تجبر الـ planner على خطة سيئة.
#
# الحل: REFRESH CONCURRENTLY كل 30 دقيقة. CONCURRENTLY متاح لأن الـ MV
# لها unique index (idx_mv_active_user_limits_user_id). هذا لا يحجب
# القراءة (عكس REFRESH العادي).
#
# SAFETY:
#   - PostgreSQL فقط (SQLite/MySQL لا يدعمان MATERIALIZED VIEW)
#   - لو فشل REFRESH (مثلاً MV غير موجودة)، نُسجّل تحذيراً ونُكمل
#   - first run بعد 5 دقائق من الإقلاع (ليس فوراً — يعطي وقت للإقلاع)
_MV_REFRESH_INTERVAL_SEC = 1800  # 30 دقيقة
_MV_REFRESH_INITIAL_DELAY_SEC = 300  # 5 دقائق بعد الإقلاع


async def refresh_active_user_limits_mv() -> None:
    """تحديث mv_active_user_limits كل 30 دقيقة عبر REFRESH CONCURRENTLY."""
    try:
        await asyncio.sleep(_MV_REFRESH_INITIAL_DELAY_SEC)
    except asyncio.CancelledError:
        raise
    while True:
        try:
            db_type = str(getattr(DB, "DB_TYPE", "sqlite")).lower().strip()
            if not db_type.startswith("postgres"):
                # SQLite/MySQL لا يدعمان MATERIALIZED VIEW
                await asyncio.sleep(3600)
                continue
            # REFRESH CONCURRENTLY: لا يحجب القراءة (يتطلب unique index
            # الذي أنشأناه في database.py:2998).
            await DB.execute(
                "REFRESH MATERIALIZED VIEW CONCURRENTLY "
                "mv_active_user_limits"
            )
            logger.info(
                "🔄 mv_active_user_limits: REFRESH CONCURRENTLY OK"
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            err_lower = str(e).lower()
            if "does not exist" in err_lower or "concurrently" in err_lower:
                # MV غير موجودة بعد أو لا unique index — تخطّي بصمت
                logger.debug(
                    "mv_refresh: تخطّي (%s)", str(e)[:80])
            else:
                logger.warning(
                    "⚠️ mv_refresh: فشل REFRESH: %s", str(e)[:120])
        try:
            await asyncio.sleep(_MV_REFRESH_INTERVAL_SEC)
        except asyncio.CancelledError:
            raise


def _resolve_hostname() -> Optional[str]:
    for var in (
        "RENDER_EXTERNAL_HOSTNAME", "RENDER_EXTERNAL_URL",
        "RAILWAY_PUBLIC_DOMAIN", "WEBHOOK_URL", "PUBLIC_URL",
        "BOT_HOSTNAME", "FLY_APP_NAME",
    ):
        val = (os.getenv(var) or "").strip()
        if not val:
            continue
        if val.startswith("http"):
            try:
                n = urlparse(val).netloc
                if n:
                    logger.info("✅ HOSTNAME from %s: %s", var, n)
                    return n
            except Exception:
                continue
        else:
            logger.info("✅ HOSTNAME from %s: %s", var, val)
            return val
    heroku_app = (os.getenv("HEROKU_APP_NAME") or "").strip()
    if heroku_app:
        return f"{heroku_app}.herokuapp.com"
    if _FALLBACK_HOSTNAME:
        logger.warning("🚨 NO HOSTNAME — HARDCODED fallback: %s", _FALLBACK_HOSTNAME)
        return _FALLBACK_HOSTNAME
    logger.error("❌ FATAL: no hostname and _FALLBACK_HOSTNAME empty")
    return None

def _resolve_port() -> int:
    try:
        default_port = int(getattr(CONFIG, "WEB_PORT", None) or 10000)
    except (TypeError, ValueError):
        default_port = 10000
    raw = os.getenv("PORT")
    if raw is None or str(raw).strip() == "":
        return default_port
    try:
        port = int(str(raw).strip())
        if 1 <= port <= 65535:
            return port
    except (TypeError, ValueError):
        pass
    return default_port

async def _watch_runner(runner, shutdown_event: asyncio.Event, port: int) -> None:
    try:
        await asyncio.sleep(3.0)
    except asyncio.CancelledError:
        raise
    probe_failures = 0
    health_url = f"http://127.0.0.1:{port}/health"
    _timeout = aiohttp.ClientTimeout(total=_WATCHER_HEALTH_TIMEOUT, connect=2)
    _connector = aiohttp.TCPConnector(limit=2, ttl_dns_cache=60, keepalive_timeout=30)
    async with aiohttp.ClientSession(timeout=_timeout, connector=_connector) as session:
        while not shutdown_event.is_set():
            try:
                async with session.get(health_url) as resp:
                    await resp.read()
                    if 200 <= resp.status < 400:
                        probe_failures = 0
                    else:
                        probe_failures += 1
                        logger.warning(
                            "⚠️ health returned %d (%d/%d)",
                            resp.status, probe_failures, _WATCHER_MAX_PROBE_FAILURES,
                        )
                        if probe_failures >= _WATCHER_MAX_PROBE_FAILURES:
                            logger.error(
                                "❌ health probe failed %d مرات — إغلاق",
                                probe_failures,
                            )
                            shutdown_event.set()
                            return
                await asyncio.sleep(_WATCHER_INTERVAL)
            except asyncio.CancelledError:
                raise
            except Exception as _e:
                probe_failures += 1
                logger.debug("health probe failure %d/%d: %s",
                             probe_failures, _WATCHER_MAX_PROBE_FAILURES, _e)
                if probe_failures >= _WATCHER_MAX_PROBE_FAILURES:
                    logger.error("❌ health probe failed %d مرات — إغلاق",
                                 probe_failures)
                    shutdown_event.set()
                    return
                await asyncio.sleep(_WATCHER_INTERVAL)

async def run_task_with_retry(task_func, *args, task_name=""):
    consecutive_failures = 0
    _first_start = True
    while True:
        try:
            if _first_start:
                logger.info("▶️ BG-TASK: %s — بدأ", task_name or "?")
                _first_start = False
            await task_func(*args)
            consecutive_failures = 0
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            raise
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as e:
            consecutive_failures += 1
            logger.error("❌ Task %s crashed: %s", task_name, e)
            delay = min(5 * consecutive_failures, 60)
            await asyncio.sleep(delay)

async def cleanup_locks():
    while True:
        try:
            await DB.cleanup_user_locks(max_idle_seconds=3600)
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("❌ cleanup_locks: %s", e)
            await asyncio.sleep(60)

async def contest_cleanup(app: Application):
    try:
        await asyncio.sleep(300)
    except asyncio.CancelledError:
        raise
    while True:
        try:
            winners = await DB.auto_declare_expired_contests()
            if winners:
                for w in winners:
                    winner_id = w.get("winner_id")
                    if winner_id:
                        try:
                            msg = f"🎉 <b>مبروك!</b>\n\nلقد فزت في <b>{_html_escape(str(w.get('title') or 'مسابقة'))}</b>!"
                            await app.bot.send_message(chat_id=winner_id, text=msg, parse_mode="HTML")
                        except asyncio.CancelledError:
                            raise
                        except Exception as notify_error:
                            logger.error(
                                "CONTEST-WINNER-NOTIFICATION-FAILED "
                                "| contest_id=%s winner_id=%s error=%s",
                                w.get("contest_id"), winner_id, notify_error,
                                exc_info=True,
                            )
                        try:
                            await asyncio.sleep(0.5)
                        except asyncio.CancelledError:
                            raise
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("❌ contest_cleanup: %s", e)
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            raise

# ═══════════════════════════════════════════════════════════════════
# post_init / post_stop hooks
# ═══════════════════════════════════════════════════════════════════

async def _run_post_init_hooks(app: Application) -> None:
    if app.bot_data.get("_post_init_executed"):
        logger.debug("post_init already executed — skip")
        return
    app.bot_data["_post_init_executed"] = True
    _post_init = getattr(app, "_post_init", None) or getattr(app, "post_init", None)
    if not callable(_post_init):
        logger.debug("post_init غير مضبوط — skip")
        return
    logger.info("✅ post_init مُدار من PTB.initialize() — لا استدعاء يدوي")

async def _run_post_stop_hooks(app: Application) -> None:
    if app.bot_data.get("_post_stop_executed"):
        logger.debug("post_stop already executed — skip")
        return
    app.bot_data["_post_stop_executed"] = True

    _post_stop = getattr(app, "_post_stop", None) or getattr(app, "post_stop", None)
    if callable(_post_stop):
        logger.info("✅ post_stop: managed by PTB (no manual call)")
    else:
        logger.debug("post_stop غير مضبوط — skip")

_polling_state = {"running": False}

async def _stop_polling_mode(app: Application) -> None:
    if not _polling_state["running"]:
        if app.updater is not None:
            try:
                if getattr(app.updater, "running", False):
                    await app.updater.stop()
            except Exception:
                pass
        return
    try:
        await _run_post_stop_hooks(app)
    finally:
        _polling_state["running"] = False
        if app.updater is not None:
            try:
                await app.updater.stop()
            except Exception:
                pass

async def _diag_incoming(update, context):
    try:
        msg = update.effective_message
        chat = update.effective_chat
        if not msg or not chat or chat.type not in ("group", "supergroup"):
            return
        try:
            markup = getattr(msg, "reply_markup", None)
            rows = getattr(markup, "inline_keyboard", None) or []
            btn_count = sum(len(r or []) for r in rows)
        except Exception:
            btn_count = 0
        fwd_origin = getattr(msg, "forward_origin", None)
        fwd_chat = getattr(msg, "forward_from_chat", None)
        logger.info(
            "📥 INCOMING | chat=%s msg=%s | text=%s caption=%s photo=%s "
            "video=%s doc=%s audio=%s voice=%s anim=%s sticker=%s vn=%s "
            "poll=%s | fwd_origin=%s fwd_chat=%s auto_fwd=%s | btn_count=%d",
            chat.id, msg.message_id,
            bool(getattr(msg, "text", None)),
            bool(getattr(msg, "caption", None)),
            bool(getattr(msg, "photo", None)),
            bool(getattr(msg, "video", None)),
            bool(getattr(msg, "document", None)),
            bool(getattr(msg, "audio", None)),
            bool(getattr(msg, "voice", None)),
            bool(getattr(msg, "animation", None)),
            bool(getattr(msg, "sticker", None)),
            bool(getattr(msg, "video_note", None)),
            bool(getattr(msg, "poll", None)),
            type(fwd_origin).__name__ if fwd_origin is not None else None,
            getattr(fwd_chat, "id", None) if fwd_chat is not None else None,
            bool(getattr(msg, "is_automatic_forward", False)),
            btn_count,
        )
    except Exception as _e:
        logger.debug("_diag_incoming error: %s", _e)

def _resolve_admin_guard(context) -> Set[int]:
    global _ADMIN_GUARD_WARNED
    allowed = context.bot_data.get("admin_ids")
    if allowed:
        return allowed
    try:
        fallback: Set[int] = set()
        _pid = int(getattr(CONFIG, "PRIMARY_OWNER_ID", 0) or 0)
        if _pid:
            fallback.add(_pid)
        for _d in (getattr(CONFIG, "DEVELOPER_IDS", []) or []):
            try:
                _di = int(_d)
                if _di:
                    fallback.add(_di)
            except (TypeError, ValueError):
                continue
        if not fallback and not _ADMIN_GUARD_WARNED:
            logger.warning(
                "⚠️ ADMIN GUARD: قائمة الأدمن فارغة — كل الأوامر الإدارية ستُرفض. "
                "تحقق من PRIMARY_OWNER_ID و DEVELOPER_IDS."
            )
            _ADMIN_GUARD_WARNED = True
        return fallback
    except Exception:
        return set()

# ═══════════════════════════════════════════════════════════════════
# v5.7.20: `_send_long_text` الآمن
# ═══════════════════════════════════════════════════════════════════

_HTML_TAG_RE = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)[^>]*?(/?)>")


def _safe_split_text(text: str, max_len: int) -> List[str]:
    chunks: List[str] = []
    while len(text) > max_len:
        split_at = -1
        for sep in ("\n\n", "\n", "، ", ". ", "،", " "):
            pos = text.rfind(sep, 0, max_len)
            if pos > max_len // 2:
                split_at = pos + len(sep)
                break
        if split_at <= 0:
            split_at = max_len
        chunks.append(text[:split_at].rstrip())
        text = text[split_at:].lstrip()
    if text:
        chunks.append(text)
    return chunks


def _balance_html_tags(chunk: str) -> Tuple[str, str]:
    stack: List[str] = []
    for m in _HTML_TAG_RE.finditer(chunk):
        is_close = m.group(0).startswith("</")
        is_selfclose = m.group(2) == "/"
        tag_name = m.group(1).lower()
        if is_selfclose:
            continue
        if is_close:
            if stack and stack[-1] == tag_name:
                stack.pop()
        else:
            stack.append(tag_name)
    closing = "".join(f"</{t}>" for t in reversed(stack))
    reopening = "".join(f"<{t}>" for t in stack)
    return chunk + closing, reopening


async def _send_long_text(msg, text: str, chunk_size: int = 4000, reply_markup=None) -> None:
    if not text:
        try:
            await msg.reply_text("(لا توجد نتائج)")
        except Exception:
            pass
        return

    if len(text) <= chunk_size:
        try:
            await msg.reply_text(text, parse_mode='HTML', reply_markup=reply_markup)
            return
        except Exception:
            try:
                await msg.reply_text(text, reply_markup=reply_markup)
            except Exception:
                pass
            return

    raw_chunks = _safe_split_text(text, chunk_size - 100)
    total = len(raw_chunks)

    carryover = ""
    for i, raw in enumerate(raw_chunks, 1):
        full = carryover + raw
        balanced, carryover = _balance_html_tags(full)
        header = f"<i>({i}/{total})</i>\n\n" if total > 1 else ""

        chunk_rm = reply_markup if i == total else None
        try:
            await msg.reply_text(header + balanced, parse_mode='HTML', reply_markup=chunk_rm)
        except Exception as _e:
            logger.debug(f"_send_long_text chunk {i} HTML failed: {_e}")
            try:
                plain = re.sub(r"<[^>]+>", "", header + balanced)
                await msg.reply_text(plain, reply_markup=chunk_rm)
            except Exception:
                pass

        try:
            await asyncio.sleep(0.3)
        except asyncio.CancelledError:
            raise

async def cmd_ping(update, context):
    user = update.effective_user
    if user is None:
        return
    allowed = _resolve_admin_guard(context)
    if not allowed or user.id not in allowed:
        return
    try:
        msg = update.effective_message
        if msg is None:
            return
        t0 = time.monotonic()
        try:
            if _HAS_REPLY_PARAMETERS and ReplyParameters is not None:
                sent = await msg.reply_text(
                    "🏓 قياس...",
                    reply_parameters=ReplyParameters(message_id=msg.message_id),
                )
            else:
                sent = await msg.reply_text("🏓 قياس...", reply_to_message_id=msg.message_id)
        except TypeError:
            sent = await msg.reply_text("🏓 قياس...")
        send_rtt_ms = int((time.monotonic() - t0) * 1000)
        try:
            record_bot_metric("pings_total", 1)
            record_bot_metric("ping_sum_ms", send_rtt_ms)
            _cur_min = _BOT_METRICS.get("ping_min_ms")
            if _cur_min is None or send_rtt_ms < _cur_min:
                _BOT_METRICS["ping_min_ms"] = send_rtt_ms
            _cur_max = _BOT_METRICS.get("ping_max_ms")
            if _cur_max is None or send_rtt_ms > _cur_max:
                _BOT_METRICS["ping_max_ms"] = send_rtt_ms
        except Exception:
            pass
        lines = ["🏓 <b>Pong</b>", "", f"⚡ <b>RTT:</b> <code>{send_rtt_ms}ms</code>"]
        try:
            await sent.edit_text("\n".join(lines), parse_mode='HTML')
        except Exception:
            pass
    except Exception as e:
        logger.error("❌ /ping error: %s", e)

async def cmd_restart(update, context):
    user = update.effective_user
    if user is None:
        return
    allowed = _resolve_admin_guard(context)
    if not allowed or user.id not in allowed:
        return
    msg = update.effective_message
    if msg is None:
        return

    await msg.reply_text(
        "🔄 <b>تم استلام الأمر</b>\n\n"
        "⏳ جاري إغلاق البوت بالكامل لتنظيف الذاكرة...\n"
        "🚀 سيتم تشغيله تلقائياً من جديد خلال 30-60 ثانية.",
        parse_mode="HTML"
    )
    global _RESTART_REQUESTED
    shutdown_event = _ACTIVE_SHUTDOWN_EVENT
    if shutdown_event is None:
        logger.error("Admin restart rejected: main shutdown event is unavailable")
        await msg.reply_text(
            "❌ تعذّر بدء إعادة التشغيل الآمنة؛ لم يتم إيقاف البوت."
        )
        return

    _RESTART_REQUESTED = True
    logger.warning(
        "Admin restart requested; graceful shutdown scheduled (user_id=%s)",
        user.id,
    )
    shutdown_event.set()

async def cmd_posts_stats(update, context):
    user = update.effective_user
    if user is None:
        return
    allowed = _resolve_admin_guard(context)
    if not allowed or user.id not in allowed:
        return
    msg = update.effective_message
    if msg is None:
        return

    _db_type = str(getattr(DB, "DB_TYPE", "sqlite")).lower().strip()
    if _db_type.startswith("postgres"):
        _recent_cutoff_sql = "NOW() - INTERVAL '24 hours'"
    elif _db_type in ("mysql", "mariadb"):
        _recent_cutoff_sql = "NOW() - INTERVAL 24 HOUR"
    else:
        _recent_cutoff_sql = "datetime('now', '-24 hours')"

    async def _try_count(sql: str, params=None):
        try:
            row = await DB.fetchone(sql, params)
            if row is None:
                return 0, None
            n = row.get('n', 0) if isinstance(row, dict) else (row[0] if row else 0)
            return int(n or 0), None
        except Exception as _e:
            return None, f"{type(_e).__name__}: {str(_e)[:60]}"

    cnt_total, _ = await _try_count("SELECT COUNT(*) AS n FROM posts")
    # Keep the time expression in SQL: PostgreSQL expects an integer for
    # posts.published and a datetime expression for created_at, not strings
    # bound as query parameters.
    cnt_p1, err_p1 = await _try_count(
        "SELECT COUNT(*) AS n FROM posts "
        f"WHERE published = ? AND created_at > {_recent_cutoff_sql}",
        (1,),
    )

    lines = ["📊 <b>إحصائيات النشر</b>", ""]
    lines.append(f"✅ total: <b>{cnt_total or 0}</b>")
    if err_p1:
        lines.append(f"⚠️ published (24h): <i>تعذّر الحساب</i>")
    else:
        lines.append(f"✅ published (24h): <b>{cnt_p1 or 0}</b>")
    uptime_s = int(time.monotonic() - _BOT_METRICS.get("started_at", time.monotonic()))
    lines.append(f"⏱️ uptime: <code>{uptime_s}s</code>")
    try:
        await msg.reply_text("\n".join(lines), parse_mode='HTML')
    except Exception:
        pass

async def cmd_db_errors(update, context):
    user = update.effective_user
    if user is None:
        return
    allowed = _resolve_admin_guard(context)
    if not allowed or user.id not in allowed:
        return
    msg = update.effective_message
    if msg is None:
        return

    if _fn_diagnose_findings_only is None:
        try:
            await msg.reply_text(
                "❌ <b>غير متاح</b>\n\n"
                "`diagnose_findings_only()` غير موجود.\n"
                "تأكد من نشر `db_diagnostics.py v7.3.0` أو أحدث.",
                parse_mode='HTML',
            )
        except Exception:
            pass
        return

    try:
        await msg.reply_text("⏳ جاري فحص قاعدة البيانات...")
        text = await _fn_diagnose_findings_only()

        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        keyboard_rows: list = []
        if _fn_get_fixable_warnings is not None:
            try:
                fixable = _fn_get_fixable_warnings()
                for idx in sorted(fixable.keys()):
                    fix_action_id, fix_label = fixable[idx]
                    keyboard_rows.append([InlineKeyboardButton(
                        fix_label,
                        callback_data=f"db_fix:{fix_action_id}",
                    )])
            except Exception as _e:
                logger.warning("⚠️ get_fixable_warnings failed: %s", _e)

        keyboard_rows.append([InlineKeyboardButton(
            "🔄 إعادة الفحص",
            callback_data="db_fix:refresh",
        )])

        reply_markup = InlineKeyboardMarkup(keyboard_rows) if keyboard_rows else None
        await _send_long_text(msg, text, reply_markup=reply_markup)
    except Exception as e:
        logger.error("❌ /db_errors: %s", e, exc_info=True)
        try:
            await msg.reply_text(
                f"❌ <b>خطأ في الفحص:</b>\n"
                f"<code>{_html_escape(str(e)[:200])}</code>",
                parse_mode='HTML',
            )
        except Exception:
            pass


async def handle_db_fix_callback(update, context):
    """v9.7.39: يعالج ضغطات أزرار 'أصلح' في تقرير كشف الأخطاء."""
    query = update.callback_query
    if query is None:
        return
    user = query.from_user
    if user is None:
        return

    allowed = _resolve_admin_guard(context)
    if not allowed or user.id not in allowed:
        try:
            await query.answer("❌ غير مصرح", show_alert=True)
        except Exception:
            pass
        return

    data = query.data or ""
    if not data.startswith("db_fix:"):
        return

    action = data[len("db_fix:"):]

    try:
        await query.answer("⏳ جاري التنفيذ...")
    except Exception:
        pass

    if action == "refresh":
        try:
            if _fn_diagnose_findings_only is None:
                await query.edit_message_text("❌ غير متاح", parse_mode='HTML')
                return
            text = await _fn_diagnose_findings_only()
            from telegram import InlineKeyboardButton, InlineKeyboardMarkup
            keyboard_rows: list = []
            if _fn_get_fixable_warnings is not None:
                try:
                    fixable = _fn_get_fixable_warnings()
                    for idx in sorted(fixable.keys()):
                        fix_action_id, fix_label = fixable[idx]
                        keyboard_rows.append([InlineKeyboardButton(
                            fix_label,
                            callback_data=f"db_fix:{fix_action_id}",
                        )])
                except Exception:
                    pass
            keyboard_rows.append([InlineKeyboardButton(
                "🔄 إعادة الفحص",
                callback_data="db_fix:refresh",
            )])
            reply_markup = InlineKeyboardMarkup(keyboard_rows) if keyboard_rows else None
            await query.edit_message_text(
                text, parse_mode='HTML', reply_markup=reply_markup)
        except Exception as _e:
            logger.error("❌ db_fix refresh: %s", _e)
            try:
                await query.edit_message_text(
                    f"❌ فشل التحديث: {_html_escape(str(_e)[:150])}",
                    parse_mode='HTML')
            except Exception:
                pass
        return

    if _fn_execute_fix is None:
        try:
            await query.edit_message_text("❌ execute_fix غير متاح", parse_mode='HTML')
        except Exception:
            pass
        return

    try:
        result = await _fn_execute_fix(action)
        success = result.get("success", False)
        message = result.get("message", "")
        affected = result.get("affected", 0)

        icon = "✅" if success else "❌"
        full_text = f"{icon} <b>نتيجة الإصلاح</b>\n\n{message}"

        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        keyboard_rows = [[InlineKeyboardButton(
            "🔄 إعادة الفحص",
            callback_data="db_fix:refresh",
        )]]
        reply_markup = InlineKeyboardMarkup(keyboard_rows)

        try:
            await query.edit_message_text(
                full_text, parse_mode='HTML', reply_markup=reply_markup)
        except Exception:
            try:
                await query.message.reply_text(
                    full_text, parse_mode='HTML', reply_markup=reply_markup)
            except Exception:
                pass

        logger.info(
            "🔧 db_fix: action=%s success=%s affected=%d user=%d",
            action, success, affected, user.id)
    except Exception as _e:
        logger.error("❌ db_fix execute(%s): %s", action, _e, exc_info=True)
        try:
            await query.edit_message_text(
                f"❌ خطأ غير متوقع: {_html_escape(str(_e)[:150])}",
                parse_mode='HTML')
        except Exception:
            pass

async def cmd_db_full_check(update, context):
    user = update.effective_user
    if user is None:
        return
    allowed = _resolve_admin_guard(context)
    if not allowed or user.id not in allowed:
        return
    msg = update.effective_message
    if msg is None:
        return

    if _fn_diagnose_with_errors is None:
        try:
            await msg.reply_text(
                "❌ <b>غير متاح</b>\n\n"
                "`diagnose_with_errors()` غير موجود.\n"
                "تأكد من نشر `db_diagnostics.py v7.3.0` أو أحدث.",
                parse_mode='HTML',
            )
        except Exception:
            pass
        return

    try:
        await msg.reply_text(
            "⏳ جاري التشخيص الكامل + كشف الأخطاء\n"
            "⏱️ (قد يستغرق 10-30 ثانية — يرجى الانتظار...)"
        )
        text = await _fn_diagnose_with_errors()
        await _send_long_text(msg, text)
    except Exception as e:
        logger.error("❌ /db_full_check: %s", e, exc_info=True)
        try:
            await msg.reply_text(
                f"❌ <b>خطأ في التشخيص:</b>\n"
                f"<code>{_html_escape(str(e)[:200])}</code>",
                parse_mode='HTML',
            )
        except Exception:
            pass

# ═══════════════════════════════════════════════════════════════════
# Main
# ═══════════════════════════════════════════════════════════════════

async def main():
    global _ACTIVE_SHUTDOWN_EVENT, _RESTART_REQUESTED
    _set_health_ready(False)
    t_start = time.monotonic()
    _RESTART_REQUESTED = False
    _shutdown_event = asyncio.Event()
    _ACTIVE_SHUTDOWN_EVENT = _shutdown_event

    _early_web_app = None
    _early_runner = None
    _early_site = None
    _managed_bots_task: Optional[asyncio.Task] = None
    _commands_task: Optional[asyncio.Task] = None

    def _on_shutdown_signal(sig_name: str):
        logger.info("🛑 تلقّيت %s", sig_name)
        _shutdown_event.set()

    try:
        _loop_for_signals = asyncio.get_running_loop()
        _signals_to_hook = [signal.SIGTERM, signal.SIGINT]
        if hasattr(signal, "SIGHUP"):
            _signals_to_hook.append(signal.SIGHUP)
        for _sig in _signals_to_hook:
            try:
                _loop_for_signals.add_signal_handler(
                    _sig, lambda s=_sig: _on_shutdown_signal(s.name)
                )
            except (NotImplementedError, RuntimeError, ValueError):
                pass
    except Exception:
        pass

    _early_port = _resolve_port()
    _boot_state["port"] = _early_port
    try:
        _early_web_app, _early_runner, _early_site = await _start_early_health_server(_early_port)
        if _early_runner is None:
            logger.error(
                "❌ EARLY-HEALTH: فشل تماماً — متابعة بدون خادم مبكر. "
                "Render قد يقتل الخدمة عند أول فحص صحة.")
    except Exception as _eh_e:
        logger.error("❌ EARLY-HEALTH init: %s", _eh_e, exc_info=True)
        _early_web_app = None
        _early_runner = None
        _early_site = None

    logger.info("🔪 FORCE-KILL-PREVIOUS: بدء الفحص...")
    try:
        _killed = await _force_kill_previous_instance()
        if _killed > 0:
            logger.warning("🔪 قتلت %d نسخة قديمة", _killed)
    except Exception as _e:
        logger.warning("⚠️ فشل قتل النسخة القديمة: %s", _e)

    if _MARK_PROCESS_START_FN is not None:
        try:
            _MARK_PROCESS_START_FN()
            logger.info("🕐 mark_process_start()")
        except Exception:
            pass

    try:
        CONFIG.validate()
    except ValueError as e:
        logger.error("❌ %s", e)
        raise SystemExit(1)

    bot_token = _get_bot_token()
    if not bot_token:
        logger.error("❌ BOT_TOKEN غير محدّد أو غير صالح")
        raise SystemExit(1)

    logger.info("🌿 %s", CONFIG.BOT_NAME)
    logger.info("👨‍💼 المالك: %s", CONFIG.PRIMARY_OWNER_ID)

    logger.info(
        "📦 bot.py: v5.7.31 | kill_prev=on | init_retry=on | webhook_force=on | "
        "webhook_verify=on | updater_stop=on | published_true_fix=on | "
        "hotfix_removed=on | "
        "diag_incoming=%r | "
        "detectors=%s | layers=%d | fallback_hostname=%r | "
        "allow_polling_env=%r | alias_fix=on | cmds_reordered=on | "
        "post_stop_fix=on | admin_safe_retry=on(%dx,%.1fs) | admin_restart=on | "
        "restart_exitcode=on | db_errors_cmd=on | html_chunking_fix=on | "
        "early_health=on | bg_managed_bots=on | bg_commands=on | early_port=%d | "
        "stagger=%.1fs | admin_collect_timeout=%.0fs | index_hints=off(auto) | "
        "perf_sd1=on(uc_active_idx) | perf_sd2=on(mv_refresh+batch_flush+par_analysis) | "
        "perf_sd3=on(slowmode_bg+penalty_parallel) | "
        "perf_sd4=on(ratelimiter_release_fix+warn_parallel+penalty_msg_bg) | "
        "perf_sd5=on(db_pool_min20+ratelimiter_30concurrent+send_timeout_2s)",
        _DIAG_INCOMING,
        _SPAM_DETECTOR_VERSION or "N/A",
        _SPAM_DETECTOR_LAYERS_COUNT,
        _FALLBACK_HOSTNAME,
        os.getenv("ALLOW_POLLING", ""),
        _ADMIN_COLLECT_MAX_ATTEMPTS,
        _ADMIN_COLLECT_RETRY_DELAY_SEC,
        _early_port,
        _BG_TASK_STAGGER_SEC,
        _ADMIN_COLLECT_TIMEOUT_SEC,
    )

    if not _verify_command_handlers():
        logger.error("❌ دوال الأوامر الحرجة مفقودة — الخروج")
        raise SystemExit(1)
    if not _verify_db_config():
        logger.error("❌ إعدادات DB — الخروج")
        raise SystemExit(1)

    t0 = time.monotonic()
    if hasattr(DB, 'pre_initialize'):
        _db_init_ok = await DB.pre_initialize()
    else:
        _db_init_ok = await initialize_db()
    if not _db_init_ok:
        logger.critical(
            "❌ DB bootstrap failed; refusing to start handlers or report readiness"
        )
        raise RuntimeError("database initialization failed")
    logger.info("⏱️ DB init: %.2fs", time.monotonic() - t0)

    # 🆕 v5.7.27: حُذف _log_index_recommendations() — كان يطبع توصيات
    # فهارس خاطئة (أعمدة غير موجودة: expires_at, posts.status). الفهارس
    # الحقيقية تُنشأ تلقائياً عبر DB._create_indexes_postgres.

    try:
        _ping = await DB.fetchone("SELECT 1 AS ok")
        logger.info("✅ DB ping: %s", _ping)
        logger.info("✅ DB type (post-init): %s",
                    str(getattr(DB, "DB_TYPE", "unknown")).upper())
    except Exception as _e:
        logger.warning("⚠️ DB ping (non-fatal): %s", _e)

    try:
        if hasattr(DB, "migrate_reminders_columns"):
            await DB.migrate_reminders_columns()
    except Exception as _e:
        logger.warning("⚠️ migrate_reminders_columns: %s", _e)

    for dev_id in CONFIG.DEVELOPER_IDS:
        try:
            await DB.register_user(dev_id)
        except Exception:
            pass
    try:
        await DB.register_user(CONFIG.PRIMARY_OWNER_ID)
    except Exception:
        pass

    t1 = time.monotonic()
    KeyboardFactory.load_config()
    available_langs = TranslationManager.get_available_languages()
    for lang in available_langs:
        TranslationManager.load_translation(lang)
    logger.info("✅ %d لغة في %.2fs", len(available_langs), time.monotonic() - t1)

    t_warmup = time.monotonic()
    try:
        await warmup_all()
        logger.info("⏱️ Warmup: %.2fs", time.monotonic() - t_warmup)
    except Exception as e:
        logger.warning("⚠️ Warmup: %s", e)

    port = _early_port
    hostname = _resolve_hostname()

    _allow_polling = os.getenv("ALLOW_POLLING", "0").strip() == "1"

    if not hostname:
        if not _allow_polling:
            logger.error(
                "❌ FATAL: Webhook hostname لا يمكن تحديده.\n"
                "   الحل: RENDER_EXTERNAL_HOSTNAME أو FALLBACK_HOSTNAME\n"
                "   أو (غير موصى): ALLOW_POLLING=1\n"
                "   رفض الإقلاع."
            )
            raise SystemExit(1)

    if hostname:
        logger.info("🌐 WEBHOOK mode FORCED: hostname=%s", hostname)
    else:
        logger.warning("⚠️ POLLING mode (ALLOW_POLLING=1)")

    t_app = time.monotonic()
    _req_pool, _upd_pool = _build_http_request_pools()
    _app_builder = Application.builder().token(bot_token)
    if _req_pool is not None and _upd_pool is not None:
        _app_builder = (
            _app_builder
            .request(_req_pool)
            .get_updates_request(_upd_pool)
        )
        logger.info("🚀 HTTPXRequest pools applied (req=32/upd=8)")

    app = _app_builder.build()
    app.bot_data['start_time'] = time.monotonic()

    _boot_state["app"] = app

    if hostname:
        logger.info("⏳ انتظار Telegram release (webhook mode)...")
        _rel_ok = await _wait_for_telegram_release()
        if not _rel_ok:
            logger.warning("⚠️ Telegram release timeout — app.initialize سيعيد المحاولة")

    _init_ok = await _initialize_with_retry(app)
    if not _init_ok:
        logger.error("❌ فشل app.initialize() — الخروج")
        try:
            await asyncio.wait_for(app.shutdown(), timeout=5.0)
        except Exception as _sd_e:
            logger.debug("app.shutdown() after init failure: %s", _sd_e)
        raise SystemExit(1)
    logger.info("⏱️ App init: %.2fs", time.monotonic() - t_app)

    try:
        await app.start()
        logger.info("✅ app.start()")
    except RuntimeError as _e:
        if "already running" not in str(_e).lower():
            raise

    # ════════════════════════════════════════════════════════════════
    # 🆕 v5.7.23 FIX-UPDATER-STOP:
    # في webhook mode، app.start() يبدأ Updater.start_polling() تلقائياً
    # (PTB v20 design). هذا يسبب 409 Conflict من Telegram كل مرة يحاول
    # getUpdates (webhook مسجل). الحل: أوقف الـ updater صراحةً.
    # ════════════════════════════════════════════════════════════════
    if hostname and app.updater is not None:
        try:
            _upd_running = getattr(app.updater, "running", False)
            if _upd_running:
                await app.updater.stop()
                logger.info(
                    "🛑 updater.stop() — polling disabled (webhook mode) "
                    "| صفر Conflict بعد الآن"
                )
            else:
                logger.debug("updater not running — nothing to stop")
        except Exception as _us_e:
            logger.warning("⚠️ updater.stop() failed: %s", _us_e)

    try:
        _BOT_METRICS["started_at"] = time.monotonic()
    except Exception:
        pass

    _tg_warm_ok = await _warmup_telegram_api(app)
    if not _tg_warm_ok:
        logger.info("ℹ️ Telegram API warmup لم ينجح")

    if _HAS_WARMUP_DETECTORS and _warmup_detectors_pool_fn is not None:
        try:
            logger.info("🔥 warmup_detectors_pool: blocking...")
            _warm_t0 = time.monotonic()
            _warm_result = await asyncio.wait_for(
                _warmup_detectors_pool_fn(), timeout=30.0
            )
            if _warm_result:
                logger.info("✅ detectors ready in %.1fs", time.monotonic() - _warm_t0)
        except asyncio.TimeoutError:
            logger.warning("⚠️ detectors warmup timeout (30s)")
        except asyncio.CancelledError:
            raise
        except Exception as _we:
            logger.warning("⚠️ detectors warmup: %s", _we)

    try:
        import gc as _gc_t
        _gc_t.collect()
        logger.info("🧹 gc.collect()")
    except Exception:
        pass

    async def _start_managed_bots_bg():
        try:
            from managed_bots_runner import start_all_managed_bots
            _t_mb = time.monotonic()
            _managed_apps = await start_all_managed_bots()
            _ok = sum(1 for ok in _managed_apps.values() if ok)
            logger.info(
                "✅ managed_bots (bg): %d/%d في %.1fs",
                _ok, len(_managed_apps), time.monotonic() - _t_mb)
        except ImportError as _ie:
            logger.warning("⚠️ managed_bots (bg): %s", _ie)
        except Exception as _mb_e:
            logger.error("❌ managed_bots (bg): %s", _mb_e, exc_info=True)

    try:
        _managed_bots_task = asyncio.create_task(
            _start_managed_bots_bg(),
            name="managed-bots-start-bg")
        logger.info("🚀 managed_bots: spawned في background (لا يحجب)")
    except Exception as _mb_spawn_e:
        logger.error("❌ managed_bots: فشل create_task: %s", _mb_spawn_e)
        _managed_bots_task = None

    _spawn_gil_lag_monitor()

    try:
        _register_message_shutdown(app)
        logger.info("✅ message shutdown handlers")
    except Exception:
        pass

    if _GROUP_LOG_INIT_AVAILABLE and _GROUP_LOG_AVAILABLE:
        _init_group_log_instance(app)

    _admin_ids, _admin_critical_empty = await _collect_admin_ids_with_retry()

    if _admin_critical_empty:
        logger.critical(
            "🔴 ADMIN EMPTY: البوت يعمل لكن كل الأوامر الإدارية ستُرفض.\n"
            "   ✅ الحل: أضف PRIMARY_OWNER_ID أو DEVELOPER_IDS في config.py\n"
            "   أو سجّل مشرفاً في جدول admins عبر DB مباشرة.\n"
            "   البوت لن يتوقف (تجنّب boot loop) — أصلح الإعدادات فوراً."
        )
    else:
        logger.info("👥 الأدمن: %d (%s)", len(_admin_ids), _admin_ids)
    app.bot_data["admin_ids"] = set(_admin_ids)

    async def _register_commands_bg():
        try:
            for _scope in (
                BotCommandScopeDefault(),
                BotCommandScopeAllPrivateChats(),
                BotCommandScopeAllGroupChats(),
            ):
                try:
                    await app.bot.delete_my_commands(scope=_scope)
                except Exception:
                    pass

            try:
                await app.bot.set_my_commands(
                    PUBLIC_COMMANDS,
                    scope=BotCommandScopeAllPrivateChats())
                logger.info("✅ %d أمراً عاماً (bg)", len(PUBLIC_COMMANDS))
            except Exception as _e:
                logger.error("❌ الأوامر العامة (bg): %s", _e)

            try:
                await app.bot.set_my_commands(
                    GROUP_COMMANDS,
                    scope=BotCommandScopeAllGroupChats())
                logger.info("✅ %d أمراً للمجموعات (bg)", len(GROUP_COMMANDS))
            except Exception as _e:
                logger.error("❌ أوامر المجموعات (bg): %s", _e)

            _admin_full_list = PUBLIC_COMMANDS + ADMIN_COMMANDS
            _ok_count = 0
            for _admin_id in _admin_ids:
                try:
                    await app.bot.set_my_commands(
                        _admin_full_list,
                        scope=BotCommandScopeChat(chat_id=_admin_id))
                    _ok_count += 1
                except Exception:
                    pass
            logger.info(
                "✅ أوامر الأدمن (bg): %d/%d | إجمالي ADMIN_COMMANDS=%d",
                _ok_count, len(_admin_ids), len(ADMIN_COMMANDS))
        except asyncio.CancelledError:
            raise
        except Exception as _e:
            logger.error("❌ _register_commands_bg: %s", _e, exc_info=True)

    try:
        _commands_task = asyncio.create_task(
            _register_commands_bg(),
            name="register-commands-bg")
        logger.info("🚀 set_my_commands: spawned في background (لا يحجب)")
    except Exception as _cmd_spawn_e:
        logger.error("❌ commands: فشل create_task: %s", _cmd_spawn_e)
        _commands_task = None

    if _DIAG_INCOMING and _HAS_TYPE_HANDLER:
        try:
            app.add_handler(
                TypeHandler(_TgUpdate, _diag_incoming),
                group=-100,
            )
            logger.info(
                "🔔 DIAG_INCOMING=1 — TypeHandler تشخيصي مُسجّل "
                "(group=-100, Update, log level=info)."
            )
        except Exception as _e:
            logger.error("❌ فشل تسجيل DIAG handler: %s", _e)
    elif _DIAG_INCOMING and not _HAS_TYPE_HANDLER:
        logger.warning("⚠️ DIAG_INCOMING=1 لكن TypeHandler غير متاح")

    _group_msg_filter = _GROUP_CHAT_FILTER & filters.UpdateType.MESSAGE & ~filters.COMMAND

    try:
        _hg_timed = _wrap_handler_with_timing(MessageHandlers.handle_group, "handle_group")
        app.add_handler(MessageHandler(_group_msg_filter, _hg_timed), group=-1)
        logger.info("✅ handle_group [timed]")
    except Exception as _e:
        logger.error("❌ handle_group: %s", _e)

    if hasattr(MessageHandlers, "handle_edited"):
        try:
            _he_timed = _wrap_handler_with_timing(MessageHandlers.handle_edited, "handle_edited")
            app.add_handler(
                MessageHandler(_GROUP_CHAT_FILTER & filters.UpdateType.EDITED_MESSAGE, _he_timed),
                group=-1,
            )
            logger.info("✅ handle_edited [timed]")
        except Exception as _e:
            logger.error("❌ handle_edited: %s", _e)

    try:
        _hs_timed = _wrap_handler_with_timing(MessageHandlers.handle_service, "handle_service")
        app.add_handler(
            MessageHandler(filters.StatusUpdate.ALL & _GROUP_CHAT_FILTER, _hs_timed),
            group=-1,
        )
        logger.info("✅ handle_service [timed]")
    except Exception as _e:
        logger.error("❌ handle_service: %s", _e)

    for _name, _fn in (
        ("start", CommandHandlers.start),
        ("help", CommandHandlers.help_command),
        ("trial", CommandHandlers.trial),
        ("subscribe", CommandHandlers.subscribe),
        ("support", CommandHandlers.support),
        ("developer", CommandHandlers.developer),
        ("stats", CommandHandlers.stats),
        ("language", CommandHandlers.language),
        ("contests", CommandHandlers.contests),
        ("replies", CommandHandlers.replies_command),
        ("grant", CommandHandlers.grant),
        ("set_min_interval", CommandHandlers.set_min_interval),
        ("gift_plans", CommandHandlers.gift_plans),
        ("redeem_gift", CommandHandlers.redeem_gift),
        ("syncgroup", CommandHandlers.syncgroup),
        ("security", CommandHandlers.security),
        ("panel", CommandHandlers.panel),
        ("lock", CommandHandlers.lock),
        ("unlock", CommandHandlers.unlock),
        ("ban", CommandHandlers.ban),
        ("mute", CommandHandlers.mute),
        ("warn", CommandHandlers.warn),
        ("kick", CommandHandlers.kick),
        ("restrict", CommandHandlers.restrict),
        ("unban", CommandHandlers.unban),
        ("pin", CommandHandlers.pin),
        ("register_hidden_owner", CommandHandlers.register_hidden_owner),
        ("remove_hidden_owner", CommandHandlers.remove_hidden_owner),
        ("add_hidden_admin", CommandHandlers.add_hidden_admin),
        ("remove_hidden_admin", CommandHandlers.remove_hidden_admin),
        ("list_hidden_admins", CommandHandlers.list_hidden_admins),
        ("mood", CommandHandlers.mood),
        ("admin", CommandHandlers.admin),
        ("broadcast", CommandHandlers.broadcast),
        ("health", CommandHandlers.health),
        ("set_force", CommandHandlers.set_force),
        ("set_update_ch", CommandHandlers.set_update_ch),
        ("set_log_ch", CommandHandlers.set_log_ch),
        ("add_admin", CommandHandlers.add_admin),
        ("remove_admin", CommandHandlers.remove_admin),
        ("export_replies", CommandHandlers.export_replies),
        ("import_replies", CommandHandlers.import_replies),
        ("backup", CommandHandlers.backup),
        ("restore", CommandHandlers.restore),
        ("auto_publish", CommandHandlers.auto_publish),
        ("auto_recycle", CommandHandlers.auto_recycle),
        ("channels", CommandHandlers.channels),
        ("posts", CommandHandlers.posts),
        ("db_diag", CommandHandlers.db_diag),
        ("db_vacuum", CommandHandlers.db_vacuum),
    ):
        try:
            app.add_handler(CommandHandler(_name, _fn))
        except Exception as _e:
            logger.warning("⚠️ /%s: %s", _name, _e)

    if _admin_ids:
        try:
            app.add_handler(CommandHandler("ping", cmd_ping, filters=filters.User(_admin_ids)))
        except Exception:
            app.add_handler(CommandHandler("ping", cmd_ping))
    else:
        app.add_handler(CommandHandler("ping", cmd_ping))

    if _admin_ids:
        try:
            app.add_handler(CommandHandler("restart", cmd_restart, filters=filters.User(_admin_ids)))
        except Exception:
            app.add_handler(CommandHandler("restart", cmd_restart))
    else:
        app.add_handler(CommandHandler("restart", cmd_restart))

    if _admin_ids:
        try:
            app.add_handler(CommandHandler("posts_stats", cmd_posts_stats, filters=filters.User(_admin_ids)))
        except Exception:
            app.add_handler(CommandHandler("posts_stats", cmd_posts_stats))
    else:
        app.add_handler(CommandHandler("posts_stats", cmd_posts_stats))

    if _admin_ids:
        try:
            app.add_handler(CommandHandler("db_errors", cmd_db_errors, filters=filters.User(_admin_ids)))
        except Exception:
            app.add_handler(CommandHandler("db_errors", cmd_db_errors))
    else:
        app.add_handler(CommandHandler("db_errors", cmd_db_errors))

    try:
        app.add_handler(CallbackQueryHandler(
            handle_db_fix_callback,
            pattern=r"^db_fix:",
        ))
        logger.info("✅ db_fix callback handler registered")
    except Exception as _e:
        logger.error("❌ db_fix callback handler: %s", _e)

    if _admin_ids:
        try:
            app.add_handler(CommandHandler("db_full_check", cmd_db_full_check, filters=filters.User(_admin_ids)))
        except Exception:
            app.add_handler(CommandHandler("db_full_check", cmd_db_full_check))
    else:
        app.add_handler(CommandHandler("db_full_check", cmd_db_full_check))

    try:
        app.add_handler(CommandHandler("autoblocked", _handle_autoblocked_command))
    except Exception:
        pass

    if _HAS_DB_IDLE_CMD and _handle_db_idle_command is not None:
        try:
            app.add_handler(CommandHandler("db_idle", _handle_db_idle_command))
        except Exception:
            pass

    if _HAS_CACHE_STATS_CMD and _handle_cache_stats_command is not None:
        try:
            app.add_handler(CommandHandler("cache_stats", _handle_cache_stats_command))
        except Exception:
            pass

    if _cmd_fullhealth is not None:
        try:
            app.add_handler(CommandHandler("fullhealth", _cmd_fullhealth))
        except Exception:
            pass

    if _cmd_latency is not None:
        try:
            app.add_handler(CommandHandler("latency", _cmd_latency))
        except Exception:
            pass

    if hasattr(MessageHandlers, "handle_cancel"):
        try:
            app.add_handler(CommandHandler("cancel", MessageHandlers.handle_cancel), group=1)
        except Exception:
            pass

    if _MAINT_CMDS_AVAILABLE and callable(register_maintenance_commands):
        try:
            register_maintenance_commands(app)
        except Exception as _e:
            logger.error("❌ db_maintenance_commands: %s", _e)

    app.add_handler(PreCheckoutQueryHandler(pre_checkout))
    app.add_handler(MessageHandler(
        filters.SUCCESSFUL_PAYMENT & filters.ChatType.PRIVATE,
        successful_payment,
    ))

    try:
        register_channels_list_handlers(app)
    except Exception as e:
        logger.error("❌ [1/6] channels_list: %s", e)

    if _NAV_FIX_AVAILABLE and callable(register_nav_fix):
        try:
            register_nav_fix(app)
        except Exception as e:
            logger.error("❌ [2/6] NAV_FIX: %s", e)

    if _CH_DELETE_AVAILABLE and callable(register_delete_confirmation):
        try:
            register_delete_confirmation(app)
        except Exception as _e:
            logger.error("❌ [3/6] channels_delete: %s", _e)

    if _GROUP_LOG_AVAILABLE:
        try:
            register_group_log_handlers(app)
        except Exception as e:
            logger.error("❌ [4/6] group_log: %s", e)

    _analytics_registered = False
    if _ANALYTICS_REGISTER_AVAILABLE and callable(_register_analytics_handlers):
        try:
            if _register_analytics_handlers(app):
                _analytics_registered = True
                logger.info("✅ [5/6] handlers_analytics")
        except Exception as _e:
            logger.error("❌ [5/6] analytics: %s", _e)

    if not _analytics_registered:
        if (_ANALYTICS_HANDLERS_AVAILABLE and _show_analytics_menu is not None
                and _handle_analytics_callback is not None):
            try:
                app.add_handler(CallbackQueryHandler(_show_analytics_menu, pattern=r"^admin_analytics$"))
                app.add_handler(CallbackQueryHandler(
                    _handle_analytics_callback,
                    pattern=(
                        r"^(growth_30d_btn|top_channels_btn|publish_stats_btn|"
                        r"channels_rate_btn|subscriptions_btn|pool_live_btn|"
                        r"slow_queries_btn|export_excel_btn|"
                        r"full_health_btn|latency_btn|"
                        r"databases_btn|autotune_btn|files_btn|"
                        r"audit_btn|audit_md_btn|audit_json_btn|"
                        r"refresh_btn)$"
                    ),
                ))
            except Exception as _e:
                logger.error("❌ [5/6] analytics fallback: %s", _e)

    if not _analytics_registered:
        try:
            app.add_handler(CommandHandler("analytics", _show_analytics_menu))
            logger.info("✅ /analytics → show_analytics_menu (fallback)")
        except Exception as _e:
            logger.warning("⚠️ /analytics fallback: %s", _e)

    try:
        from handlers.handlers_managed_bots import register_managed_bots_handlers
        register_managed_bots_handlers(app)
    except Exception as _mb_e:
        logger.error("❌ [5.5/6] managed_bots: %s", _mb_e)

    try:
        app.add_handler(CallbackQueryHandler(CallbackHandlers.handle))
        logger.info("✅ [6/6] CallbackHandlers.handle")
    except Exception as _e:
        logger.error("❌ [6/6] callback: %s", _e)

    try:
        _hp_timed = _wrap_handler_with_timing(MessageHandlers.handle_private, "handle_private")
        app.add_handler(MessageHandler(
            (filters.TEXT | filters.PHOTO | filters.VIDEO | filters.Document.ALL
             | filters.AUDIO | filters.VOICE | filters.ANIMATION
             | filters.Sticker.ALL | filters.VIDEO_NOTE)
            & filters.ChatType.PRIVATE & ~filters.COMMAND
            & ~filters.SUCCESSFUL_PAYMENT,
            _hp_timed,
        ))
        logger.info("✅ handle_private [timed]")
    except Exception as _e:
        logger.error("❌ handle_private: %s", _e)

    app.add_handler(ChatJoinRequestHandler(MessageHandlers.handle_join_request))
    app.add_error_handler(ErrorHandler.handle_error)

    try:
        chat_member.register(app)
    except Exception as _e:
        logger.error("❌ ChatMemberHandler: %s", _e)

    if _MEMBERSHIP_AVAILABLE and callable(register_membership_handlers):
        try:
            register_membership_handlers(app)
        except Exception as _e:
            logger.error("❌ MembershipHandler: %s", _e)

    tasks: List[asyncio.Task] = []
    _bg_task_specs: List[Tuple[str, Any, tuple]] = [
        ("payment_notification_outbox", payment_notification_outbox_loop, (app.bot,)),
        ("keep_alive", keep_alive, ()),
        ("weekly_perf_report", _weekly_perf_report, (app.bot,)),
        ("auto_publish", BackgroundTasks.auto_publish, (app.bot,)),
        ("auto_backup", BackgroundTasks.auto_backup, ()),
        ("reminders", BackgroundTasks.reminders, (app.bot,)),
        ("heartbeat", BackgroundTasks.heartbeat, (app.bot,)),
        ("flush_usage", BackgroundTasks.flush_usage_periodically, ()),
        ("expire_subscriptions", BackgroundTasks.expire_subscriptions, ()),
        ("sync_admins", BackgroundTasks.sync_admins_periodically, (app.bot,)),
        ("expire_penalties", BackgroundTasks.expire_penalties_periodically, ()),
        ("cleanup_old_data", BackgroundTasks.cleanup_old_data, ()),
        ("cache_cleanup", cache_cleanup_task, ()),
        ("cleanup_locks", cleanup_locks, ()),
        ("monitor_pool_alert", BackgroundTasks.monitor_pool_alert, (app.bot,)),
        ("contest_cleanup", contest_cleanup, (app,)),
        ("pool_health_monitor", pool_health_monitor, ()),
        ("admin_logs_cleanup", cleanup_admin_logs_periodically, ()),
        ("removed_channels_cleanup", cleanup_removed_channels_periodically, ()),
        # 🆕 v7.9.19: تحديث mv_active_user_limits كل 30 دقيقة (REFRESH CONCURRENTLY)
        ("mv_refresh", refresh_active_user_limits_mv, ()),
    ]
    if _periodic_cleanup_callable is not None:
        _bg_task_specs.append(("periodic_cleanup", _periodic_cleanup_callable, ()))
    else:
        logger.warning("⚠️ periodic_cleanup: skipped (لا callable صالح)")

    logger.info(
        "⏱️ BG-TASKS: إنشاء %d مهمة بتأخير %.1fs بين كل واحدة (%.1fs إجمالي)...",
        len(_bg_task_specs),
        _BG_TASK_STAGGER_SEC,
        len(_bg_task_specs) * _BG_TASK_STAGGER_SEC,
    )
    for _idx, (_name, _fn, _args) in enumerate(_bg_task_specs):
        if _idx > 0:
            try:
                await asyncio.sleep(_BG_TASK_STAGGER_SEC)
            except asyncio.CancelledError:
                raise
        tasks.append(asyncio.create_task(
            run_task_with_retry(_fn, *_args, task_name=_name)
        ))
        logger.debug(
            "  ✓ BG-TASK %d/%d: %s",
            _idx + 1, len(_bg_task_specs), _name,
        )

    if _MAINTENANCE_AVAILABLE and callable(_maintenance_loop):
        try:
            await asyncio.sleep(_BG_TASK_STAGGER_SEC)
        except asyncio.CancelledError:
            raise
        try:
            owner_id = int(CONFIG.PRIMARY_OWNER_ID)
        except (TypeError, ValueError):
            owner_id = None
        tasks.append(asyncio.create_task(
            run_task_with_retry(_maintenance_loop, app.bot, owner_id, task_name="maintenance")
        ))

    logger.info(
        "✅ %d مهمة خلفية — اكتمل التوزيع بعد %.1fs",
        len(tasks),
        len(tasks) * _BG_TASK_STAGGER_SEC,
    )

    app_shutdown_done = False
    try:
        if hostname:
            webhook_url = f"https://{hostname}/{bot_token}"
            logger.info("🔗 Webhook: %s", _safe_url(webhook_url))

            await app.bot.delete_webhook()
            await app.bot.set_webhook(
                url=webhook_url,
                allowed_updates=ALLOWED_UPDATES,
                secret_token=(getattr(CONFIG, "WEBHOOK_SECRET", "") or None),
            )
            logger.info("✅ Webhook تم التعيين")

            try:
                _wb_info = await app.bot.get_webhook_info()
                _wb_url = getattr(_wb_info, "url", "") or ""
                _expected_prefix = f"https://{hostname}/"
                if _wb_url and _wb_url.startswith(_expected_prefix):
                    logger.info("✅ WEBHOOK VERIFIED: %s<TOKEN> (pending=%d)",
                                _expected_prefix,
                                getattr(_wb_info, "pending_update_count", 0))
                else:
                    logger.error("❌ WEBHOOK MISMATCH! expected=%r got=%r",
                                 _expected_prefix,
                                 _redact_token(_wb_url)[:80] if _wb_url else "(empty)")
            except Exception as _wbv_e:
                logger.warning("⚠️ Webhook verification failed: %s", _wbv_e)

            if _early_runner is not None:
                _utils_module._telegram_app = app
                await _utils_module.webhook_inbox.start_webhook_inbox_worker(
                    app, DB, DB_TYPE
                )
                _boot_state["webhook_ready"] = True
                logger.info(
                    "✅ Webhook route ACTIVE on early server :%d "
                    "(صفر نافذة انقطاع)", port)
                runner = _early_runner
            else:
                logger.warning(
                    "⚠️ early_runner غير متاح — فتح webhook عبر setup_webhook")
                runner = await setup_webhook(app, port)
                _utils_module._telegram_app = app
                await _utils_module.webhook_inbox.start_webhook_inbox_worker(
                    app, DB, DB_TYPE
                )
                _boot_state["webhook_ready"] = True

            await _run_post_init_hooks(app)
            _set_health_ready(True)
            logger.info("✅ HEALTH READY: startup hooks completed")

            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(f"http://127.0.0.1:{port}/health") as resp:
                        await resp.read()
                logger.info("🔥 تم تسخين الخادم")
            except Exception:
                pass

            watcher_task = None
            try:
                watcher_task = asyncio.create_task(
                    _watch_runner(runner, _shutdown_event, port)
                )
                await _shutdown_event.wait()
                logger.info("📴 إغلاق...")
            finally:
                if watcher_task is not None:
                    watcher_task.cancel()
                    try:
                        await watcher_task
                    except (asyncio.CancelledError, Exception):
                        pass
                try:
                    await _run_post_stop_hooks(app)
                except Exception:
                    pass
                if runner is not _early_runner:
                    try:
                        await runner.cleanup()
                    except Exception:
                        pass
        else:
            logger.warning("⚠️ POLLING mode (ALLOW_POLLING=1)")
            runner = _early_runner if _early_runner is not None else None
            if runner is None:
                logger.warning("⚠️ early_runner غير متاح — setup_webhook fallback")
                runner = await setup_webhook(app, port)
            try:
                _app_running = (getattr(app, "running", False) or getattr(app, "_running", False))
                if not _app_running:
                    raise RuntimeError("app.running=False")
                _polling_state["running"] = True
                await app.updater.start_polling(
                    allowed_updates=ALLOWED_UPDATES,
                )
                logger.warning("⚠️ POLLING STARTED")
                await _run_post_init_hooks(app)
                _set_health_ready(True)
                logger.info("✅ HEALTH READY: polling startup completed")
                await _shutdown_event.wait()
                logger.info("📴 إغلاق...")
            finally:
                try:
                    await _stop_polling_mode(app)
                except Exception:
                    pass
                if runner is not _early_runner:
                    try:
                        await runner.cleanup()
                    except Exception:
                        pass
    finally:
        _set_health_ready(False)
        # Stop accepting new webhook updates before draining the worker.
        _utils_module._telegram_app = None
        _shutdown_dependencies_stopped = True
        try:
            _webhook_stopped = await _utils_module.webhook_inbox.stop_webhook_inbox_worker(
                # A user-requested restart must not abandon the claimed command
                # update: wait until its handler and durable completion finish.
                timeout=None if _RESTART_REQUESTED else 10.0
            )
            if _webhook_stopped is False:
                _shutdown_dependencies_stopped = False
                logger.error("Webhook inbox still active; DB close is blocked")
        except Exception:
            _shutdown_dependencies_stopped = False
            logger.exception("Webhook inbox worker shutdown failed")
        if _NOTIFY_TASKS:
            try:
                done, pending = await asyncio.wait(
                    set(_NOTIFY_TASKS), timeout=_NOTIFY_SHUTDOWN_TIMEOUT
                )
                if pending:
                    for task in pending:
                        task.cancel()
                    done_after_cancel, pending = await asyncio.wait(
                        pending, timeout=2.0
                    )
                if pending:
                    _shutdown_dependencies_stopped = False
                    logger.error(
                        "%d notification task(s) remain active; DB close blocked",
                        len(pending),
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                _shutdown_dependencies_stopped = False
                logger.exception("Notification task drain failed")

        for task, label, timeout in (
            (_GIL_LAG_MONITOR_TASK, "GIL lag monitor", 3.0),
            (_commands_task, "command registration", 3.0),
            (_managed_bots_task, "managed-bot startup", 5.0),
        ):
            try:
                if not await _cancel_and_drain_task(task, timeout, label):
                    _shutdown_dependencies_stopped = False
            except asyncio.CancelledError:
                _shutdown_dependencies_stopped = False
                logger.warning("%s drain was cancelled", label)
            except Exception:
                _shutdown_dependencies_stopped = False
                logger.exception("%s drain failed", label)

        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            try:
                done, pending = await asyncio.wait(
                    set(tasks), timeout=_BG_TASKS_SHUTDOWN_TIMEOUT
                )
                if pending:
                    _shutdown_dependencies_stopped = False
                    logger.error(
                        "%d background task(s) remain active; DB close blocked",
                        len(pending),
                    )
            except asyncio.CancelledError:
                _shutdown_dependencies_stopped = False
                logger.warning("Background task drain was cancelled")

        if _MAINT_CMDS_AVAILABLE and callable(stop_weekly_diagnostic_task):
            try:
                stopped = await stop_weekly_diagnostic_task(timeout=3.0)
                if stopped is False:
                    _shutdown_dependencies_stopped = False
            except Exception:
                _shutdown_dependencies_stopped = False
                logger.exception("Weekly diagnostic task shutdown failed")

        if _MAINT_CMDS_AVAILABLE and callable(stop_auto_vacuum_task):
            try:
                stopped = await stop_auto_vacuum_task(timeout=3.0)
                if stopped is False:
                    _shutdown_dependencies_stopped = False
            except Exception:
                _shutdown_dependencies_stopped = False
                logger.exception("Auto-vacuum task shutdown failed")

        for shutdown_fn, label, timeout in (
            (_shutdown_log_dispatcher, "log dispatcher", 5.0),
            (_shutdown_bg_tasks, "message background", 3.0),
            (_shutdown_delete_tasks, "delayed delete", 3.0),
        ):
            try:
                stopped = await shutdown_fn(timeout=timeout)
                if stopped is False:
                    _shutdown_dependencies_stopped = False
                    logger.error(
                        "%s tasks remain active; DB close is blocked", label
                    )
            except Exception:
                _shutdown_dependencies_stopped = False
                logger.exception("%s task shutdown failed", label)

        if _sleep_probe_available:
            try:
                from sleep_probe import uninstall_sleep_probe as _sp_uninstall
                _sp_uninstall()
            except Exception:
                pass

        try:
            from managed_bots_runner import stop_all_managed_bots
            managed_stopped = await stop_all_managed_bots(timeout=15.0)
            if managed_stopped is False:
                _shutdown_dependencies_stopped = False
                logger.error("Managed bots remain active; DB close is blocked")
        except Exception as _mb_e:
            _shutdown_dependencies_stopped = False
            logger.exception("Managed bots shutdown failed: %s", _mb_e)

        global _DETECTOR_SHUTDOWN_MANAGED
        _DETECTOR_SHUTDOWN_MANAGED = True
        try:
            app_stopped = await _shutdown_main_application_and_group_log(
                app,
                _shutdown_group_log,
                app_shutdown_done=app_shutdown_done,
                shutdown_detectors=lambda: _shutdown_detector_tasks(timeout=3.0),
                dependencies_drained=_shutdown_dependencies_stopped,
            )
            if app_stopped:
                app_shutdown_done = True
            else:
                _shutdown_dependencies_stopped = False
                logger.error(
                    "Telegram/detector/GroupLog shutdown incomplete; DB close is blocked"
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            _shutdown_dependencies_stopped = False
            logger.exception(
                "Telegram application / detector / GroupLog shutdown failed"
            )

        try:
            if not await _shutdown_db_pool_if_dependencies_stopped(
                _shutdown_dependencies_stopped, timeout=5.0
            ) and _shutdown_dependencies_stopped:
                logger.error("DB pool close did not complete")
        except Exception:
            logger.exception("DB pool close failed")

        if _early_runner is not None:
            try:
                await _early_runner.cleanup()
                logger.info("🗑️ EARLY-HEALTH runner cleaned up")
            except Exception as _ehc_e:
                logger.debug("early_runner.cleanup: %s", _ehc_e)

        _remove_pid_file()

    if _ACTIVE_SHUTDOWN_EVENT is _shutdown_event:
        _ACTIVE_SHUTDOWN_EVENT = None
    logger.info("👋 انتهت دورة حياة البوت (%.2fs)", time.monotonic() - t_start)


if __name__ == "__main__":
    _loop = None
    try:
        _loop = asyncio.new_event_loop()
        asyncio.set_event_loop(_loop)
        _loop.run_until_complete(main())
        if _RESTART_REQUESTED:
            logger.warning("Graceful admin restart cleanup complete; exiting for Render restart")
            sys.exit(1)
    except KeyboardInterrupt:
        logger.info("\n👋 تم الإيقاف")
    except SystemExit:
        raise
    except Exception as e:
        logger.error("❌ خطأ: %s", e, exc_info=True)
        traceback.print_exc()
        sys.exit(1)
    finally:
        if _loop is not None:
            try:
                try:
                    pending = asyncio.all_tasks(_loop)
                except Exception:
                    pending = set()
                try:
                    _current = asyncio.current_task()
                    pending = {t for t in pending if t is not _current}
                except Exception:
                    pass
                _retained_executor_task = _pending_detector_executor_shutdown_task()
                _preserved_tasks = (
                    {_retained_executor_task}
                    if _retained_executor_task is not None else set()
                )
                if pending:
                    _loop.run_until_complete(
                        _cancel_and_drain_pending_tasks(
                            pending, timeout=5.0, label="final event-loop",
                            preserve_tasks=_preserved_tasks,
                        )
                    )
                try:
                    _app_for_fallback = _boot_state.get("app")
                    _updater_for_fallback = getattr(
                        _app_for_fallback, "updater", None
                    )
                    app_active = bool(
                        _app_for_fallback is not None
                        and getattr(_app_for_fallback, "running", False)
                    )
                    updater_active = bool(
                        _updater_for_fallback is not None
                        and getattr(_updater_for_fallback, "running", False)
                    )
                    if (
                        not _DETECTOR_SHUTDOWN_MANAGED
                        and not app_active
                        and not updater_active
                    ):
                        if _DETECTORS_HAS_SHUTDOWN_HELPER:
                            _result = None
                            try:
                                _result = _shutdown_default_executor_fn(_loop)
                            except TypeError:
                                try:
                                    _result = _shutdown_default_executor_fn()
                                except TypeError:
                                    _result = _shutdown_default_executor_fn(timeout=5.0)
                            if asyncio.iscoroutine(_result):
                                _loop.run_until_complete(_result)
                        elif callable(_shutdown_detector_pool_fn):
                            _shutdown_detector_pool_fn()
                    elif app_active or updater_active:
                        logger.error(
                            "Skipping final detector executor shutdown while "
                            "Telegram Application/Updater is still active"
                        )
                except Exception:
                    logger.exception("Final detector executor shutdown failed")

                # If the bounded retry still has a live retained task, closing
                # its loop would strand its completion callback. Keep the loop
                # object alive and let interpreter/thread shutdown finish it.
                _retained_executor_task = _pending_detector_executor_shutdown_task()
                if _retained_executor_task is not None:
                    logger.critical(
                        "Default executor shutdown remains active after final "
                        "bounded wait; preserving event loop to avoid cancelling "
                        "or stranding its shutdown task"
                    )
                else:
                    try:
                        _loop.run_until_complete(_loop.shutdown_asyncgens())
                    except Exception:
                        pass
                    try:
                        _loop.close()
                        logger.info("✅ event loop closed")
                    except Exception:
                        pass
            except Exception:
                pass