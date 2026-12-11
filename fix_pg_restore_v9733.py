#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_pg_restore_v9733.py — تفعيل الاستعادة على PostgreSQL من داخل البوت
========================================================================
المشكلة (v9.7.32 وما قبل):
    زر الاستعادة يرد دائماً بـ
    "⚠️ الاستعادة غير مدعومة على PostgreSQL. استخدم pgAdmin يدوياً."
    لأن فرع admin_restore_file في handlers_callback.py يرفض أي DB_TYPE
    غير sqlite قبل أن يحاول الاستعادة أصلاً.

الحل (v9.7.33-PG-RESTORE):
    1) handlers/pg_restore_fix.py (موجود في الريبو) يوفّر:
       - SQLite .db → استعادة data-only داخل معاملة واحدة
         (TRUNCATE + نسخ + تحويل أنواع + إصلاح sequences + تحقق).
       - pg_dump نصي/مضغوط → psql -f.
       - pg_dump بصيغة custom (PGDMP) → pg_restore.
    2) هذا السكربت يوصّل handlers_callback.py بالموديول:
       - يضيف _PG_RESTORE_LOCK + _PG_RESTORE_TIMEOUT_SECONDS.
       - يضيف CallbackHandlers._do_pg_restore (مهمة خلفية كاملة:
         نسخة أمان → إغلاق اتصالات البوت → الاستعادة → إعادة
         الاتصال إياً كانت النتيجة → تقرير للمطوّر).
       - يستبدل فرع الرفض بفرع postgres يطلق المهمة.
       - يوسّع قائمة النسخ (backup_*.db/.dump/.dump.gz/.sql/.sql.gz)
         وتنظيف النسخ القديمة (backup_* بدل backup_*.db فقط).

ملاحظة تصميمية: هذا الملف لا يحتوي أي شرطة مائلة عكسية (backslash)
إطلاقاً — كل التسلسلات مثل newline تُبنى بـ chr(92)+chr(110) في وقت
التشغيل — ليكون محصّناً تماماً ضد أي فقدان لمستويات التهريب عند
نقله عبر JSON/API.

التشغيل:  python3 fix_pg_restore_v9733.py
          (idempotent — إعادة التشغيل آمنة)
يُنفَّذ تلقائياً في Docker build (انظر سطر RUN في Dockerfile).
"""

import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parent / "handlers" / "handlers_callback.py"

# رمز بديل يُستبدل وقت التشغيل بـ backslash+n (تسلسل newline في الكود المولَّد)
_NL_TOKEN = "{NL}"
_NL_VALUE = chr(92) + chr(110)  # حرفياً: شرطة مائلة + n


def _fail(msg: str):
    print(f"❌ fix_pg_restore_v9733: {msg}")
    sys.exit(1)


def _replace_once(text: str, old: str, new: str, tag: str) -> str:
    n = text.count(old)
    if n != 1:
        _fail(f"anchor '{tag}' count={n} (expected 1) — "
              f"الملف تغيّر؟ التعديل لم يُطبَّق")
    return text.replace(old, new, 1)


def main() -> None:
    if not TARGET.exists():
        _fail(f"الملف غير موجود: {TARGET}")
    src = TARGET.read_text(encoding="utf-8")

    if "_PG_RESTORE_LOCK" in src and "_do_pg_restore" in src:
        print("✅ fix_pg_restore_v9733: مطبَّق مسبقاً (idempotent) — تخطٍ")
        return

    # ── 1) ثوابت القفل والمهلة ──────────────────────────────
    A1 = """_BACKUP_TIMEOUT_SECONDS = float(
    getattr(CONFIG, 'BACKUP_TIMEOUT_SECONDS', 300.0))"""
    N1 = A1 + """

# 🆕 v9.7.33-PG-RESTORE: استعادة النسخ على PostgreSQL من داخل البوت
# (قفل يمنع استعادتين متوازيتين + مهلة تنفيذ 15 دقيقة)
_PG_RESTORE_LOCK = asyncio.Lock()
_PG_RESTORE_TIMEOUT_SECONDS = 900.0"""
    src = _replace_once(src, A1, N1, "constants")

    # ── 2) تنظيف النسخ القديمة: كل الصيغ لا .db فقط ────────────
    A2 = """                    def _cleanup_old_backups() -> int:
                        backups = sorted(
                            PATHS.BACKUPS.glob("backup_*.db"),
                            key=lambda x: x.stat().st_mtime,
                            reverse=True)"""
    N2 = """                    def _cleanup_old_backups() -> int:
                        backups = sorted(
                            PATHS.BACKUPS.glob("backup_*"),
                            key=lambda x: x.stat().st_mtime,
                            reverse=True)"""
    src = _replace_once(src, A2, N2, "cleanup_glob")

    # ── 3) قائمة النسخ: كل الصيغ المدعومة ─────────────────────
    A3 = """            def _collect_backups():
                try:
                    items = sorted(
                        PATHS.BACKUPS.glob("backup_*.db"),
                        key=lambda x: x.stat().st_mtime,
                        reverse=True)[:MAX_BACKUPS]"""
    N3 = """            def _collect_backups():
                try:
                    _seen_backups = set()
                    _items = []
                    for _pat in ("backup_*.db", "backup_*.dump",
                                 "backup_*.dump.gz", "backup_*.sql",
                                 "backup_*.sql.gz"):
                        for _b in PATHS.BACKUPS.glob(_pat):
                            if _b.name not in _seen_backups:
                                _seen_backups.add(_b.name)
                                _items.append(_b)
                    items = sorted(_items,
                        key=lambda x: x.stat().st_mtime,
                        reverse=True)[:MAX_BACKUPS]"""
    src = _replace_once(src, A3, N3, "collect_glob")

    # ── 4) فرع الاستعادة: postgres مدعوم الآن ──────────────────
    A4 = """                try: _db_type = getattr(DB, "DB_TYPE", "sqlite")
                except Exception: _db_type = "sqlite"
                if _db_type != "sqlite":
                    _unsup_key = ('restore_postgres_unsupported'
                                  if _db_type == "postgres"
                                  else 'restore_mysql_unsupported')
                    await safe_edit(query,
                        await _trans(_unsup_key, lang, "⚠️"),
                        bot=context.bot); return"""
    N4 = """                try: _db_type = getattr(DB, "DB_TYPE", "sqlite")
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
                        bot=context.bot); return"""
    src = _replace_once(src, A4, N4, "dispatch")

    # ── 5) إدراج CallbackHandlers._do_pg_restore ───────────────
    A5 = """            try:
                await safe_send(context.bot, user_id,
                    f"❌ {str(e)[:100]}")
            except Exception: pass

    @staticmethod
    async def _show_restore_backups(update, context, query, user_id, lang):"""
    N5 = """            try:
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
        الترتيب: نسخة أمان (best-effort) → إغلاق اتصالات البوت →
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
                # 0) نسخة أمان قبل الاستعادة (best-effort pg_dump)
                try:
                    _pre = (PATHS.BACKUPS /
                        f"pre_restore_"
                        f"{TimeUtils.mecca_now().strftime('%Y%m%d_%H%M%S')}.dump")
                    if await DB.backup_database(_pre, compress=True):
                        logger.info(
                            f"🛡️ نسخة أمان قبل الاستعادة: {_pre.name}")
                except Exception as _be:
                    logger.warning(f"pre-restore safety backup: {_be}")
                # 1) إغلاق اتصالات البوت أثناء الاستعادة
                try:
                    close_fn = getattr(DB, 'close', None)
                    if callable(close_fn):
                        await close_fn(); db_closed = True
                except Exception as e:
                    logger.error(f"❌ DB close قبل الاستعادة: {e}")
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
                                "🚨 <b>خطأ حرج</b>{NL}{NL}"
                                "تمت محاولة الاستعادة لكن تعذّر إعادة "
                                "الاتصال.{NL}أعد تشغيل البوت يدوياً.",
                                parse_mode='HTML')
                        except Exception: pass
            # 4) التقرير النهائي للمستخدم
            try:
                if result.get('ok'):
                    _details = _html.escape(
                        str(result.get('detail') or '')[:1000])
                    text = _fmt(await _trans('restore_pg_success', lang,
                        "✅ <b>تمت الاستعادة على PostgreSQL</b>{NL}"
                        "{details}{NL}{NL}أعد تشغيل البوت."),
                        details=_details)
                else:
                    _err = _html.escape(
                        str(result.get('error', ''))[:200])
                    text = _fmt(await _trans('restore_pg_failed', lang,
                        "❌ <b>فشلت الاستعادة</b>{NL}<code>{err}</code>"),
                        err=_err)
                await safe_send(context.bot, user_id, text,
                                 parse_mode='HTML')
            except Exception as e:
                logger.error(f"_do_pg_restore report: {e}")

    @staticmethod
    async def _show_restore_backups(update, context, query, user_id, lang):"""

    # استبدال رموز NL بالتسلسل الحرفي newline-source (بدون شرطات مائلة في المصدر)
    N5 = N5.replace(_NL_TOKEN, _NL_VALUE)

    src = _replace_once(src, A5, N5, "method_insert")

    # ── تحقق نهائي قبل الكتابة ─────────────────────────────────
    try:
        compile(src, str(TARGET), "exec")
    except SyntaxError as e:
        _fail(f"النتيجة لا تترجم (SyntaxError: {e}) — لم تُكتب")
    for needle, tag in (("_do_pg_restore", "method"),
                        ("_PG_RESTORE_LOCK", "lock"),
                        ("restore_backup_to_postgres", "wiring")):
        if needle not in src:
            _fail(f"التحقق {tag} فشل")
    if _NL_TOKEN in src:
        _fail("رمز NL بقي بلا استبدال")

    TARGET.write_text(src, encoding="utf-8")
    print("✅ fix_pg_restore_v9733: تم تفعيل الاستعادة على PostgreSQL "
          "في handlers_callback.py "
          "(فرع الاستعادة + _do_pg_restore + قائمة النسخ الموسعة)")


if __name__ == "__main__":
    main()
