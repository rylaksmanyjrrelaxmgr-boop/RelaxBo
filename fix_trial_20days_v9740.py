#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
fix_trial_20days_v9740.py — v9.7.40 TRIAL-20D (idempotent, build-time)
================================================================================
التجربة المجانية: 30 يوماً → 20 يوماً + رسالة التفعيل بلا ذكر المدة.

نفس نمط fix_pool_headroom_v9738.py: يُطبَّق عند build time داخل الصورة،
idempotent (التشغيل الثاني لا يغيّر شيئاً)، وبلا متغيرات بيئة.

التعديلات:
1) database_subscriptions.py :: activate_trial
   - trial_end = now + timedelta(days=30) → days=20
   - days_granted = 30 → days_granted = 20
   - توثيق الدالة: 30 → 20
2) locales/ar.json
   - "trial_activated": "🎉 تم تفعيل التجربة المجانية! المدة: {days} يوم"
     → "🎉 تم تفعيل التجربة المجانية"  (بدون ذكر المدة، حسب الطلب)
3) handlers/handlers_command.py + handlers/handlers_callback.py
   - النصوص الافتراضية (fallback) تصبح بلا ذكر المدة (للتطابق).
4) database.py :: _init_default_data
   - خطة "تجربة" الافتراضية: duration_days 30 → 20 والوصف بلا مدة
     (يؤثر على التثبيتات الجديدة فقط).
5) db_diagnostics.py
   - فحص الباقات التجريبية المكررة يطابق المدة القديمة (30) والجديدة (20).
6) database.py :: _init_default_data (فرع to_update)
   - عند كل إقلاع: أي باقة افتراضية بسعر 0 (التجربة فقط — لا توجد أخرى
     بسعر 0) تُثبَّت على المدة الافتراضية → إصلاح تلقائي للقواعد القديمة
     (30 → 20) بدون أي SQL يدوي. يعمل عبر _execute_with_conn الذي
     يحوّل placeholders لكل قواعد البيانات (PG/MySQL/SQLite).

المخرجات: تقرير في stdout. أي نمط مفقود → exit 1 (يفشل البناء ظاهراً).
================================================================================
"""

import json
import py_compile
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent

changed, already, missing = [], [], []


def patch(rel_path: str, replacements) -> None:
    """تطبيق استبدالات نصية حرفية على ملف واحد (idempotent)."""
    p = BASE / rel_path
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        missing.append(f"{rel_path}: قراءة فشلت ({e})")
        return
    original = text
    pending = []
    for old, new in replacements:
        old_count = text.count(old)
        # احسب ظهور النص الجديد خارج المقاطع القديمة فقط؛ فقد يكون
        # النص الجديد جزءاً من النص القديم (كما في رسالة التجربة).
        remainder = text.replace(old, "", 1) if old_count == 1 else text
        new_outside_old = remainder.count(new)
        if old_count == 1 and new_outside_old == 0:
            pending.append((old, new))
        elif old_count == 0 and text.count(new) == 1:
            continue
        else:
            missing.append(
                f"{rel_path}: نمط غير فريد/غير موجود "
                f"(old={old_count}, new_outside_old={new_outside_old}): {old[:70]!r}")
            return
    # لا نكتب الملف إلا بعد التحقق من جميع أنماط هذا الملف.
    for old, new in pending:
        text = text.replace(old, new, 1)
    if text != original:
        p.write_text(text, encoding="utf-8", newline="")
        changed.append(rel_path)
    else:
        already.append(rel_path)


# ── 1) المدة الفعلية للتجربة: 30 → 20 ──────────────────────────────
patch("database_subscriptions.py", [
    ("trial_end = now + timedelta(days=30)",
     "trial_end = now + timedelta(days=20)"),
    ("days_granted = 30",
     "days_granted = 20"),
    ("30   : تم تفعيل التجربة",
     "20   : تم تفعيل التجربة"),
])

# ── 2) رسالة التفعيل للمستخدم (العربية) بلا ذكر المدة ──────────────
patch("locales/ar.json", [
    ("🎉 تم تفعيل التجربة المجانية! المدة: {days} يوم",
     "🎉 تم تفعيل التجربة المجانية"),
])

# ── 3) النصوص الافتراضية في المعالجين (تطابق، تُستخدم فقط إن غاب المفتاح) ──
patch("handlers/handlers_command.py", [
    ('"✅ تم تفعيل التجربة المجانية لمدة {days} يوم"',
     '"✅ تم تفعيل التجربة المجانية"'),
])
patch("handlers/handlers_callback.py", [
    ('"✅ {days}"',
     '"✅ تم تفعيل التجربة المجانية"'),
])

# ── 4) خطة "تجربة" الافتراضية للتثبيتات الجديدة ────────────────────
# ── 4ب) إصلاح تلقائي عند الإقلاع: تثبيت مدة باقة التجربة (سعر 0) ──
_OLD_TO_UPDATE = """        if to_update:
            for p in to_update:
                try:
                    await self._execute_with_conn(
                        conn,
                        "UPDATE plans SET max_channels = ?, "
                        "max_posts = ? WHERE name = ?",
                        p["max_channels"], p["max_posts"], p["name"])
                except Exception:
                    pass
"""
_NEW_TO_UPDATE = """        if to_update:
            for p in to_update:
                try:
                    if p.get("name") == "تجربة" and p.get("price") == 0:
                        # v9.7.40 TRIAL-20D: مزامنة مدة التجربة الافتراضية.
                        await self._execute_with_conn(
                            conn,
                            "UPDATE plans SET duration_days = ? "
                            "WHERE name = ? AND price = 0 "
                            "AND duration_days = 30",
                            p["duration_days"], p["name"])
                        # حدّث الوصف الافتراضي القديم فقط؛ لا تستبدل وصفاً
                        # خصصه مالك البوت يدوياً.
                        await self._execute_with_conn(
                            conn,
                            "UPDATE plans SET description = ? "
                            "WHERE name = ? AND price = 0 "
                            "AND description = ?",
                            p["description"], p["name"],
                            "تجربة مجانية 30 يوم")
                    await self._execute_with_conn(
                        conn,
                        "UPDATE plans SET max_channels = ?, "
                        "max_posts = ? WHERE name = ?",
                        p["max_channels"], p["max_posts"], p["name"])
                except Exception as pe:
                    logger.warning(
                        f"⚠️ update default plan {p.get('name')}: {pe}")
"""
patch("database.py", [
    ('"description": "تجربة مجانية 30 يوم"',
     '"description": "تجربة مجانية"'),
    ('"price": 0, "duration_days": 30,',
     '"price": 0, "duration_days": 20,'),
    (_OLD_TO_UPDATE, _NEW_TO_UPDATE),
])

# ── 5) فحص /db_errors يتوافق مع المدة القديمة والجديدة ─────────────
patch("db_diagnostics.py", [
    ('"WHERE duration_days = 30 AND price = 0 AND is_active = 1 "',
     '"WHERE duration_days IN (20, 30) AND price = 0 AND is_active = 1 "'),
    ("باقات تجريبية (30 يوم بسعر 0) — ",
     "باقات تجريبية بسعر 0 — "),
])

# ── تحقق نهائي: JSON صالح + ترجمة Python سليمة ─────────────────────
try:
    with open(BASE / "locales" / "ar.json", "r", encoding="utf-8") as f:
        _ar = json.load(f)
    assert "{days}" not in _ar.get("trial_activated", ""), \
        "trial_activated لا يزال يحتوي {days}"
    assert _ar["trial_activated"].endswith("التجربة المجانية")
except Exception as e:
    missing.append(f"locales/ar.json: فحص JSON فشل ({e})")

# ── تحقق: إصلاح الإقلاع التلقائي موجود في database.py ───────────────
try:
    _db = (BASE / "database.py").read_text(encoding="utf-8")
    assert '"UPDATE plans SET duration_days = ? "' in _db, \
        "سطر UPDATE duration_days غير موجود"
    assert '"WHERE name = ? AND price = 0 "' in _db, \
        "شرط price = 0 غير موجود"
    assert '"AND duration_days = 30"' in _db, \
        "حماية المدة المخصصة غير موجودة"
except Exception as e:
    missing.append(f"database.py: فحص الإصلاح التلقائي فشل ({e})")

for rel in ("database_subscriptions.py", "handlers/handlers_command.py",
            "handlers/handlers_callback.py", "database.py",
            "db_diagnostics.py"):
    try:
        py_compile.compile(str(BASE / rel), doraise=True)
    except Exception as e:
        missing.append(f"{rel}: py_compile فشل ({e})")

print("── v9.7.40 TRIAL-20D ──")
print(f"  عُدّل:   {', '.join(changed) if changed else '—'}")
print(f"  مُطبَّق مسبقاً: {', '.join(already) if already else '—'}")
if missing:
    print(f"  ❌ أخطاء: {missing}")
    sys.exit(1)
print("  ✅ كل التعديلات مطبقة والمتحقق منها")
sys.exit(0)
