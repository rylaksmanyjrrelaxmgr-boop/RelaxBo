#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_pg_upload_v9735.py — النسخ المرفوعة على PostgreSQL تظهر في قائمة الاستعادة
================================================================================
المشكلة (v9.7.34 وما قبل):
    1) رفع نسخة احتياطية من داخل البوت (زر "📤 رفع نسخة") على
       PostgreSQL يحفظها باسم uploaded_<ts>_<orig> — وهذا الاسم لا
       تطابقه أي من أنماط قائمة النسخ (glob: backup_*.db / .dump /
       .dump.gz / .sql / .sql.gz) فلا تظهر في قائمة الاستعادة إطلاقاً.
       النتيجة: المستخدم يلجأ إلى psql يدوياً من Render Shell على
       الملف مباشرة — دون حماية dedup (v9.7.34) — فتفشل الاستعادة
       على تكرار group_security.chat_id وتبقى قاعدة ناقصة لا تظهر
       فيها قنوات المستخدمين.
    2) رسالة التأكيد بعد الرفع تقول "الاستعادة على postgres تُنفَّذ
       يدوياً" — معلومة قديمة: الاستعادة مدعومة الآن من داخل البوت
       (v9.7.33) مع تنظيف التكرارات (v9.7.34).

الحل (v9.7.35-UPLOAD-RESTORE):
    1) handlers/backup_upload_fix.py:
       - على PostgreSQL يُحفظ المرفوع باسم backup_upload_<ts>.db —
         فيظهر فوراً في قائمة النسخ الاحتياطية ويُستعاد بضغطة زر
         (استعادة .db SQLite binary → المسار atomic مع dedup؛
         نص SQL → psql مع dedup؛ PGDMP → pg_restore).
       - رسالة التأكيد على PostgreSQL صارت نفس رسالة SQLite
         ("يمكنك استرجاعها الآن من قائمة النسخ").
       - MySQL يبقى كما كان (uploaded_* + رسالة الاستعادة اليدوية).
    2) handlers/pg_restore_fix.py (v9.7.35-DETECT):
       - توسيع كشف "نسخة SQL نصية": بجانب توقيع pg_dump (--) نقبل
         الآن أيضاً ملفات تبدأ بـ PRAGMA / BEGIN / CREATE / INSERT
         (مثل مخرجات sqlite3 .dump) — كانت تُرفض بـ "صيغة نسخة غير
         معروفة" خطأً.

ملاحظة تحصين: هذا الملف لا يحتوي أي شرطة مائلة عكسية إطلاقاً — كل
تسلسلات التاب/السطر الجديد/NULL في الكود المُدرَج تُبنى بـ chr() في
وقت التشغيل (نفس تحصين fix_pg_restore_v9733.py / v9734 ضد فقدان
مستويات التهريب عند نقله عبر JSON/API).

التشغيل:  python3 fix_pg_upload_v9735.py  (idempotent)
يُنفَّذ تلقائياً في Docker build (انظر سطر RUN في Dockerfile).
"""

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
TARGET_BU = BASE / "handlers" / "backup_upload_fix.py"
TARGET_PG = BASE / "handlers" / "pg_restore_fix.py"


def _fail(msg: str):
    print(f"❌ fix_pg_upload_v9735: {msg}")
    sys.exit(1)


def _replace_once(text: str, old: str, new: str, tag: str) -> str:
    n = text.count(old)
    if n != 1:
        _fail(f"anchor '{tag}' count={n} (expected 1) — "
              f"الملف تغيّر؟ التعديل لم يُطبَّق")
    return text.replace(old, new, 1)


# ═════════════════════════════════════════════════════════════════════
# 1) handlers/backup_upload_fix.py — تسمية الرفع على postgres + الرسالة
# ═════════════════════════════════════════════════════════════════════

A_BU_NAME = '''
    else:
        # postgres/mysql: الاستعادة يدوية — نحفظ بالاسم الأصلي
        orig = re.sub(
            r"[^A-Za-z0-9._-]", "_",
            (doc.file_name or "backup"))[:60] or "backup"
        dest = PATHS.BACKUPS / f"uploaded_{ts}_{orig}"
'''

N_BU_NAME = '''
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
'''

A_BU_MSG = '''
    if db_type == "sqlite":
        text = _fmt_safe(
            await _t(
                'upload_backup_saved', lang,
'''

N_BU_MSG = '''
    if db_type in ("sqlite", "postgres"):
        text = _fmt_safe(
            await _t(
                'upload_backup_saved', lang,
'''


# ═════════════════════════════════════════════════════════════════════
# 2) handlers/pg_restore_fix.py — توسيع كشف SQL النصي
# ═════════════════════════════════════════════════════════════════════

A_PG_DETECT = '''
            if _PGDMP_TEXT in head or head.lstrip().startswith(b"--"):
                return await _restore_plain_sql(path, dsn)
'''

N_PG_DETECT = '''
            # 🆕 v9.7.35-DETECT: توسيع كشف SQL النصي — بجانب توقيع
            # pg_dump (--) نقبل ملفات تبدأ بـ PRAGMA / BEGIN / CREATE /
            # INSERT (مثل مخرجات sqlite3 .dump) — كانت تُرفض خطأً
            # بـ "صيغة نسخة غير معروفة".
            if (_PGDMP_TEXT in head
                    or head.lstrip().startswith(b"--")
                    or head.lstrip().startswith(b"PRAGMA")
                    or head.lstrip().startswith(b"BEGIN")
                    or head.lstrip().startswith(b"CREATE")
                    or head.lstrip().startswith(b"INSERT")):
                return await _restore_plain_sql(path, dsn)
'''


# ═════════════════════════════════════════════════════════════════════
# التنفيذ
# ═════════════════════════════════════════════════════════════════════

def main() -> None:
    if not TARGET_BU.exists():
        _fail(f"الملف غير موجود: {TARGET_BU}")
    if not TARGET_PG.exists():
        _fail(f"الملف غير موجود: {TARGET_PG}")
    bu = TARGET_BU.read_text(encoding="utf-8")
    pg = TARGET_PG.read_text(encoding="utf-8")

    bu_done = "v9.7.35-UPLOAD-RESTORE" in bu
    pg_done = "v9.7.35-DETECT" in pg
    if bu_done and pg_done:
        print("✅ fix_pg_upload_v9735: مطبَّق مسبقاً (idempotent) — تخطٍ")
        return

    # ── 1) handlers/backup_upload_fix.py ──────────────────────
    if not bu_done:
        bu = _replace_once(bu, A_BU_NAME, N_BU_NAME, "bu-naming")
        bu = _replace_once(bu, A_BU_MSG, N_BU_MSG, "bu-message")
    try:
        compile(bu, str(TARGET_BU), "exec")
    except SyntaxError as e:
        _fail(f"handlers/backup_upload_fix.py لا يترجم بعد التعديل "
              f"(SyntaxError: {e}) — لم يُكتب")

    # ── 2) handlers/pg_restore_fix.py ───────────────────────────
    if not pg_done:
        pg = _replace_once(pg, A_PG_DETECT, N_PG_DETECT, "pg-detect")
    try:
        compile(pg, str(TARGET_PG), "exec")
    except SyntaxError as e:
        _fail(f"handlers/pg_restore_fix.py لا يترجم بعد التعديل "
              f"(SyntaxError: {e}) — لم يُكتب")

    # ── تحقق نهائي ──────────────────────────────────────────────
    for needle, tag in (("backup_upload_{ts}.db", "bu-dest"),
                        ("v9.7.35-UPLOAD-RESTORE", "bu-marker"),
                        ("v9.7.35-DETECT", "pg-marker"),
                        ('startswith(b"PRAGMA")', "pg-detect-pragma")):
        if needle not in (bu + pg):
            _fail(f"التحقق {tag} فشل — needle غير موجود بعد التعديل")

    TARGET_BU.write_text(bu, encoding="utf-8")
    TARGET_PG.write_text(pg, encoding="utf-8")
    print("✅ fix_pg_upload_v9735: المرفوع على PostgreSQL يُحفظ باسم "
          "backup_upload_<ts>.db (يظهر في قائمة الاستعادة فوراً) + "
          "رسالة الاستعادة من القائمة؛ وتوسيع كشف SQL النصي "
          "(PRAGMA/BEGIN/CREATE/INSERT) في handlers/pg_restore_fix.py")


if __name__ == "__main__":
    main()
