#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
handlers/backup_upload_fix.py - إصلاح رفع ملف النسخة الاحتياطية (WAIT_BACKUP_FILE) (v1.0.0)
==================================================================================

المشكلة (مُبلَّغة من المستخدم)
-------------------------------
عند رفع ملف النسخة الاحتياطية من قائمة المطور (زر "📤 رفع نسخة" /
admin_upload_backup) يرد البوت:

    ⚠️ حالة غير مدعومة: WAIT_BACKUP_FILE
    تم إلغاء العملية.

السبب الجذري:
  1. handlers_callback.py (admin_upload_backup) يضبط
     UserState.WAIT_BACKUP_FILE ويطلب من المطور إرسال الملف.
  2. عند إرسال الملف (كمستند) تصل الرسالة إلى
     MessageHandlers.handle_private — التي لا تملك أي فرع لهذه الحالة
     (مجموعة _EXTERNAL_HANDLED_STATES لا تتطابق معها أصلاً لأن
     str(state) = "UserState.WAIT_BACKUP_FILE" بينما المجموعة تحوي
     الاسم المجرد فقط).
  3. تسقط الرسالة إلى CommandHandlers.handle_text التي لا تملك فرعاً
     للحالة أيضاً → المسار الافتراضي فيها:
     "⚠️ حالة غير مدعومة: <state_name> / تم إلغاء العملية" + مسح الحالة.
  الخلاصة: الحالة تُضبط دون وجود أي معالج يستهلكها على الإطلاق
  (نفس البنية موجودة في WAIT_IMPORT_FILE أيضاً).

الحل (هذا الملف — نمط safe_edit_fix)
-------------------------------------
تغليف MessageHandlers.handle_private بغلاف يوجّه حالة WAIT_BACKUP_FILE
إلى handle_wait_backup_file التي:
  1. تقبل الإلغاء (إلغاء / الغاء / cancel) وتنهي العملية بلطف.
  2. تحرس حراسة المطورين (CONFIG.is_developer) — مثل حراسة
     WAIT_KEYWORD في handle_text.
  3. تنزّل المستند من تليجرام (حد Bot API للتنزيل ≈20MB).
  4. تفك gzip تلقائياً إن كان الملف مضغوطاً.
  5. تفحص ترويسة SQLite قبل الحفظ (منع استعادة ملف تالف لاحقاً).
  6. تحفظه في PATHS.BACKUPS باسم backup_upload_<ts>.db ليظهر فوراً
     في قائمة الاستعادة (admin_show_backups / admin_restore_file:<name>)
     لأن القائمة تُبنى من glob("backup_*.db").
  7. تنظف النسخ القديمة (نفس سلوك _do_backup في handlers_callback).
  8. ترد تأكيداً للمطور مع زر لفتح قائمة النسخ مباشرة.
  وعلى قواعد PostgreSQL/MySQL: تحفظ الملف بالاسم الأصلي (الاستعادة
  هناك يدوية أصلاً — انظر restore_postgres_unsupported).

التثبيت
-------
يُنفَّذ من handlers/__init__.py بعد استيراد handlers_message بالكامل
(نفس نمط safe_edit_fix):

    from . import backup_upload_fix
    from . import handlers_message
    backup_upload_fix.install(handlers_message)

التغطية:
  - bot.py يسجّل MessageHandlers.handle_private مرة واحدة عند الإقلاع
    (بعد هذا الاستيراد) فيتسلسل الاستدعاء:
    timing wrapper ← هذا الغلاف ← handle_private الأصلية.
  - كل الحالات الأخرى تُمرر كما هي للسلوك الأصلي دون أي تغيير.

التحقق (قبل الدفع):
  py_compile + محاكاة 10 حالات (رفع صالح / gzip / ملف خاطئ / إلغاء /
  نص دون ملف / غير مطور / أكبر من 20MB / gzip تالف / نمط الاسم
  backup_*.db) — كلها ناجحة.
"""

import asyncio
import gzip
import logging
import re

from config import CONFIG
from utils import StateManager, safe_send

logger = logging.getLogger(__name__)

# وحدة handlers_message — تُملأ عند install() لتوفير
# _trans / _ensure_lang / _db_type / _fmt (بدون استيراد متكرر).
_HM = None

# مفاتيح الترجمة الجديدة — تُحقن أفضل جهد في TranslationManager
# (لغة ar). وكل استدعاءات _t هنا لها قيم افتراضية عربية مطابقة،
# فلا يتأثر السلوك لو فشل الحقن.
_NEW_LOCALE_KEYS = {
    "upload_backup_wait_file":
        "📤 أرسل ملف النسخة الاحتياطية <b>كمستند</b> "
        "(<code>.db</code> أو <code>.db.gz</code>).\n"
        "للإلغاء: أرسل <b>إلغاء</b>.",
    "upload_backup_too_big":
        "❌ الملف كبير جداً (حد تنزيل البوت ≈20MB).\n"
        "⚠️ اضغط النسخة بـ gzip ثم أعد إرسالها.",
    "upload_backup_download_failed":
        "❌ فشل تنزيل الملف من تليجرام.\n"
        "⚠️ حد تنزيل ملفات البوت ≈20MB — أرسل النسخة "
        "مضغوطة (gzip) ثم أعد المحاولة.",
    "upload_backup_bad_gz":
        "❌ الملف المضغوط تالف (gzip غير صالح).",
    "upload_backup_invalid_sqlite":
        "❌ الملف ليس نسخة SQLite صالحة (الترويسة غير مطابقة).",
    "upload_backup_saved":
        "✅ <b>تم رفع النسخة الاحتياطية</b>\n"
        "📁 <code>{name}</code>\n"
        "💾 {size} KB\n\n"
        "♻️ يمكنك استرجاعها الآن من قائمة النسخ.",
    "upload_backup_saved_manual":
        "✅ <b>تم حفظ الملف المرفوع</b>\n"
        "📁 <code>{name}</code>\n"
        "💾 {size} KB\n\n"
        "⚠️ الاستعادة على {db} تُنفَّذ يدوياً (pg_restore / mysql).",
    "show_backups_btn":
        "📦 النسخ الاحتياطية",
}


async def _t(key, lang, default=""):
    """ترجمة عبر وحدة handlers_message مع قيمة افتراضية مضمونة."""
    if _HM is not None:
        try:
            return await _HM._trans(key, lang, default)
        except Exception:
            pass
    return default or key


async def _lang_of(update, context) -> str:
    """لغة المستخدم عبر _ensure_lang مع رجوع آمن إلى العربية."""
    if _HM is not None:
        try:
            return await _HM._ensure_lang(update, context)
        except Exception:
            pass
    return "ar"


def _db_type_safe() -> str:
    """نوع قاعدة البيانات عبر _db_type مع رجوع آمن إلى sqlite."""
    if _HM is not None:
        try:
            return _HM._db_type()
        except Exception:
            pass
    return "sqlite"


def _fmt_safe(template, **kwargs) -> str:
    """تنسيق {placeholder} عبر _fmt مع رجوع آمن."""
    if _HM is not None:
        try:
            return _HM._fmt(template, **kwargs)
        except Exception:
            pass
    try:
        return template.format(**kwargs)
    except (KeyError, IndexError):
        return template


def _inject_locale_keys():
    """حقن مفاتيح الترجمة الجديدة في TranslationManager (أفضل جهد)."""
    try:
        from utils import TranslationManager
        tm = TranslationManager
        ar = tm._translations.get("ar")
        if ar is None:
            ar = tm._load_translation_cached("ar")
        if ar is not None and isinstance(ar, dict):
            for k, v in _NEW_LOCALE_KEYS.items():
                ar.setdefault(k, v)
        logger.debug(
            "backup_upload_fix: injected %d locale keys",
            len(_NEW_LOCALE_KEYS))
    except Exception as e:
        logger.debug("backup_upload_fix locale inject: %s", e)


async def handle_wait_backup_file(update, context) -> None:
    """
    استقبال ملف النسخة الاحتياطية المرفوع من المطور.

    الخطوات (راجع docstring الموديول): إلغاء → حراسة → مستند →
    حد الحجم → تنزيل → فك gzip → فحص SQLite → حفظ → تنظيف → تأكيد.
    """
    try:
        user_id = update.effective_user.id
    except Exception:
        return
    lang = await _lang_of(update, context)
    msg = update.effective_message

    # ─── 1) إلغاء صريح ───
    try:
        text = (msg.text or "").strip() if msg else ""
    except Exception:
        text = ""
    if text and text.lower() in ("إلغاء", "الغاء", "cancel", "/cancel"):
        StateManager.clear(user_id)
        try:
            await safe_send(
                context.bot, user_id,
                await _t('action_cancelled', lang,
                         "✅ تم إلغاء العملية."))
        except Exception:
            pass
        return

    # ─── 2) حراسة المطورين ───
    if not CONFIG.is_developer(user_id):
        StateManager.clear(user_id)
        logger.warning(
            "⛔ WAIT_BACKUP_FILE: non-developer %s — ignored", user_id)
        return

    doc = getattr(msg, "document", None) if msg else None
    if doc is None:
        # ليست مستنداً — نطلب الملف ونُبقي الحالة لإعادة المحاولة
        try:
            await safe_send(
                context.bot, user_id,
                await _t(
                    'upload_backup_wait_file', lang,
                    "📤 أرسل ملف النسخة الاحتياطية <b>كمستند</b> "
                    "(<code>.db</code> أو <code>.db.gz</code>).\n"
                    "للإلغاء: أرسل <b>إلغاء</b>."))
        except Exception:
            pass
        return

    # ─── 3) حد تنزيل Bot API (≈20MB) ───
    _max_dl = 20 * 1024 * 1024
    if doc.file_size and doc.file_size > _max_dl:
        try:
            await safe_send(
                context.bot, user_id,
                await _t(
                    'upload_backup_too_big', lang,
                    "❌ الملف كبير جداً (حد تنزيل البوت ≈20MB).\n"
                    "⚠️ اضغط النسخة بـ gzip ثم أعد إرسالها."))
        except Exception:
            pass
        return

    # ─── 4) تنزيل الملف من تليجرام ───
    data = None
    try:
        tg_file = await asyncio.wait_for(
            context.bot.get_file(doc.file_id), timeout=30.0)
        if tg_file is not None:
            raw = await asyncio.wait_for(
                tg_file.download_as_bytearray(), timeout=180.0)
            data = bytes(raw) if raw else None
    except Exception as e:
        logger.error("❌ WAIT_BACKUP_FILE download: %s", e)
        data = None
    if not data:
        try:
            await safe_send(
                context.bot, user_id,
                await _t(
                    'upload_backup_download_failed', lang,
                    "❌ فشل تنزيل الملف من تليجرام.\n"
                    "⚠️ حد تنزيل ملفات البوت ≈20MB — أرسل النسخة "
                    "مضغوطة (gzip) ثم أعد المحاولة."))
        except Exception:
            pass
        return

    # ─── 5) فك gzip تلقائياً ───
    if data[:2] == b"\x1f\x8b":
        try:
            data = await asyncio.to_thread(gzip.decompress, data)
        except Exception as e:
            logger.error("❌ WAIT_BACKUP_FILE gunzip: %s", e)
            try:
                await safe_send(
                    context.bot, user_id,
                    await _t(
                        'upload_backup_bad_gz', lang,
                        "❌ الملف المضغوط تالف (gzip غير صالح)."))
            except Exception:
                pass
            return

    # ─── 6) الحفظ في مجلد النسخ ───
    from config import PATHS
    from database import TimeUtils
    ts = TimeUtils.utc_now().strftime("%Y%m%d_%H%M%S")
    db_type = _db_type_safe()

    if db_type == "sqlite":
        if data[:16] != b"SQLite format 3\x00":
            try:
                await safe_send(
                    context.bot, user_id,
                    await _t(
                        'upload_backup_invalid_sqlite', lang,
                        "❌ الملف ليس نسخة SQLite صالحة "
                        "(الترويسة غير مطابقة)."))
            except Exception:
                pass
            return
        dest = PATHS.BACKUPS / f"backup_upload_{ts}.db"
    elif db_type == "postgres":
        # 🆕 v9.7.35-UPLOAD-RESTORE: الاستعادة على PostgreSQL مدعومة
        # الآن من داخل البوت (v9.7.33: زر الاستعادة؛ v9.7.34: dedup
        # قبل psql + إصلاح قيود PK/UNIQUE عند الإقلاع) — لذا نحفظ
        # المرفوع باسم backup_upload_<ts>.db ليظهر فوراً في قائمة
        # النسخ الاحتياطية (glob backup_*.db) ويُستعاد بضغطة زر مع
        # تنظيف التكرارات تلقائياً. صيغ الملفات كلها مقبولة لأن
        # restore_backup_to_postgres يكشف النوع من التوقيع لا من الامتداد.
        dest = PATHS.BACKUPS / f"backup_upload_{ts}.db"
    else:
        # mysql: الاستعادة يدوية — نحفظ بالاسم الأصلي
        orig = re.sub(
            r"[^A-Za-z0-9._-]", "_",
            (doc.file_name or "backup"))[:60] or "backup"
        dest = PATHS.BACKUPS / f"uploaded_{ts}_{orig}"

    try:
        def _write():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        await asyncio.to_thread(_write)
    except Exception as e:
        logger.error("❌ WAIT_BACKUP_FILE save: %s", e)
        try:
            await safe_send(
                context.bot, user_id,
                await _t('error_occurred', lang, "❌"))
        except Exception:
            pass
        return

    # ─── 7) تنظيف النسخ القديمة (نفس سلوك _do_backup) ───
    try:
        try:
            from handlers.handlers_callback_base import (
                MAX_BACKUPS as _max_backups)
        except ImportError:
            from handlers_callback_base import (
                MAX_BACKUPS as _max_backups)
    except Exception:
        _max_backups = 10
    try:
        def _cleanup() -> int:
            backups = sorted(
                PATHS.BACKUPS.glob("backup_*.db"),
                key=lambda x: x.stat().st_mtime,
                reverse=True)
            removed = 0
            for old in backups[_max_backups:]:
                try:
                    old.unlink()
                    removed += 1
                except Exception:
                    pass
            return removed
        _removed = await asyncio.to_thread(_cleanup)
        if _removed:
            logger.debug(
                "🧹 WAIT_BACKUP_FILE cleanup: %d removed", _removed)
    except Exception as _ce:
        logger.debug("WAIT_BACKUP_FILE cleanup: %s", _ce)

    # ─── 8) تأكيد للمطور + زر قائمة النسخ ───
    try:
        StateManager.clear(user_id)
    except Exception:
        pass
    size_kb = len(data) / 1024
    kb = None
    try:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                await _t('show_backups_btn', lang,
                         "📦 النسخ الاحتياطية"),
                callback_data="admin_show_backups")]])
    except Exception:
        kb = None
    if db_type in ("sqlite", "postgres"):
        text = _fmt_safe(
            await _t(
                'upload_backup_saved', lang,
                "✅ <b>تم رفع النسخة الاحتياطية</b>\n"
                "📁 <code>{name}</code>\n"
                "💾 {size} KB\n\n"
                "♻️ يمكنك استرجاعها الآن من قائمة النسخ."),
            name=dest.name, size=f"{size_kb:.1f}")
    else:
        text = _fmt_safe(
            await _t(
                'upload_backup_saved_manual', lang,
                "✅ <b>تم حفظ الملف المرفوع</b>\n"
                "📁 <code>{name}</code>\n"
                "💾 {size} KB\n\n"
                "⚠️ الاستعادة على {db} تُنفَّذ يدوياً "
                "(pg_restore / mysql)."),
            name=dest.name, size=f"{size_kb:.1f}", db=db_type)
    try:
        await safe_send(context.bot, user_id, text,
                        parse_mode='HTML', reply_markup=kb)
    except Exception:
        pass
    logger.info(
        "✅ WAIT_BACKUP_FILE: saved %s (%.1fKB) by %s",
        dest.name, size_kb, user_id)


def install(handlers_message_mod):
    """
    تغليف MessageHandlers.handle_private بحيث تُوجَّه حالة
    WAIT_BACKUP_FILE إلى handle_wait_backup_file قبل أي شيء آخر،
    وكل الحالات الأخرى تُمرر للسلوك الأصلي دون تغيير.

    يعيد الدالة المغلفة (مفيد للاختبار والتوثيق). idempotent.
    """
    global _HM
    _HM = handlers_message_mod

    _inject_locale_keys()

    MessageHandlers = handlers_message_mod.MessageHandlers
    if getattr(MessageHandlers, "_backup_upload_fix_applied", False):
        return MessageHandlers.handle_private

    orig = MessageHandlers.handle_private

    async def handle_private_fixed(update, context):
        routed = False
        try:
            if update is not None and update.effective_user is not None:
                uid = update.effective_user.id
                try:
                    state = StateManager.get(uid)
                except Exception:
                    state = None
                name = (getattr(state, "name", None)
                        if state is not None else None)
                if not name and state is not None:
                    try:
                        name = str(state).rsplit(".", 1)[-1]
                    except Exception:
                        name = None
                if name == "WAIT_BACKUP_FILE":
                    await handle_wait_backup_file(update, context)
                    routed = True
        except Exception as _route_e:
            logger.debug("backup_upload_fix route: %s", _route_e)
            routed = False
        if not routed:
            await orig(update, context)

    handle_private_fixed.__name__ = "handle_private_fixed"
    handle_private_fixed.__doc__ = (
        "v7.18.63 FIX-WAIT-BACKUP-FILE wrapper: routes WAIT_BACKUP_FILE "
        "to backup_upload_fix.handle_wait_backup_file, delegates the rest.")
    MessageHandlers.handle_private = staticmethod(handle_private_fixed)
    MessageHandlers._backup_upload_fix_applied = True

    logger.info(
        "backup_upload_fix installed: WAIT_BACKUP_FILE now handled — "
        "admin_upload_backup upload flow fixed "
        "(was: 'حالة غير مدعونة: WAIT_BACKUP_FILE / تم إلغاء العملية')")
    return handle_private_fixed
