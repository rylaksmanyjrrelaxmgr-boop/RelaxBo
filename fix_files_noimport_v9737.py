#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =====================================================================
# fix_files_noimport_v9737.py — v9.7.37-FILES-NOIMPORT
# =====================================================================
# الهدف: إصلاح أمر /files في handlers_analytics.py — المسح القديم
#        (_cmd_files_scan_sync v1.3.8) كان يستورد كل وحدات المشروع
#        ديناميكياً (115+ ملف: bot.py نفسه + ~90 سكربت fix_*.py +
#        سكربتات الترحيل) داخل thread من _AUDIT_EXECUTOR.
#
# المخاطر التي سُدّت:
#   1) SystemExit عند الاستيراد (خروج صريح في سكربت أو argparse على
#      argv العملية الحية) — SystemExit هو BaseException لا يُلتقط
#      بـ except Exception في سلسلة المسح، وasyncio Task يعيد رميه
#      → العملية كلها تُقتل. النتيجة: المستخدم يرى رسالة "جاري فحص
#      الملفات..." ثم صمت تام (الخدمة تنطفئ وتعود بإعادة تشغيل).
#   2) أي وحدة تنسد عند الاستيراد (اتصال/انتظار بلا مهلة) تعلّق
#      السكان للأبد — run_in_executor لا يُلغى بمهلة wait_for (60s)،
#      فيبقى thread من الاثنين محجوزاً نهائياً في كل محاولة.
#   3) import bot يعيد تنفيذ 141KB من الكود مرة ثانية داخل thread.
#
# الحل: قراءة أول 8KB من كل ملف فقط + استخراج الإصدار من docstring
#        عبر _audit_extract_version (نفس أسلوب /audit) — صفر استيراد.
#        + تحديث تسميات التقرير (محمّل/فشل الاستيراد → قراءة).
#
# ملاحظة الدفع: لا شرطة مائلة عكسية في هذا الملف إطلاقاً (راجع
# commit cc938a7).
#
# idempotent: إعادة التشغيل تتخطى بأمان.
# =====================================================================

import os
import sys

TARGET = 'handlers_analytics.py'

IDEMPOTENCY_MARKER = 'FIX-FILES-NOIMPORT-V9737'

OLD_SCAN = '''def _cmd_files_scan_sync(root: Path) -> Tuple[List, List, List, int]:
    """
    🆕 v1.3.8 FIX-CMD-FILES-SYNC: نسخة متزامنة.
    تُنفَّذ في `_AUDIT_EXECUTOR` — لا تحجب الحلقة الرئيسية أثناء استيراد
    الوحدات (importlib متزامن = 10-30s على 200 وحدة).
    """
    py_files: List[Path] = []
    try:
        for py_file in root.rglob("*.py"):
            try:
                parts = py_file.relative_to(root).parts
            except ValueError:
                continue
            if any(p in _EXCLUDED_DIRS for p in parts[:-1]):
                continue
            if py_file.name in _SKIP_FILENAMES:
                continue
            py_files.append(py_file)
            if len(py_files) >= _MAX_FILES_SCAN:
                logger.warning(
                    "cmd_files: reached %d files, truncating",
                    _MAX_FILES_SCAN,
                )
                break
    except Exception as e:
        logger.warning(f"_cmd_files_scan_sync rglob: {e}")

    py_files.sort(key=lambda p: str(p.relative_to(root)).lower())

    loaded: List[Dict[str, Any]] = []
    no_version: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []

    for py_file in py_files:
        try:
            rel = py_file.relative_to(root)
            mod_path = _file_to_module_path(rel)
            if not mod_path:
                continue

            if rel.parent == Path("."):
                candidates = [mod_path]
                if rel.name == "bot.py":
                    candidates = ["bot", "__main__"]
            else:
                candidates = [mod_path]
                if len(rel.parts) >= 2:
                    candidates.append(rel.stem)

            mod, err = _try_import_any(candidates)

            if mod is None:
                failed.append({
                    "name": str(rel),
                    "reason": err or "unknown",
                })
                continue

            ver = _extract_version(mod)
            if ver:
                loaded.append({
                    "name": str(rel),
                    "version": str(ver),
                })
            else:
                no_version.append({"name": str(rel)})
        except Exception as e:
            failed.append({
                "name": str(py_file),
                "reason": f"{type(e).__name__}: {str(e)[:80]}",
            })

    return loaded, no_version, failed, len(py_files)'''

NEW_SCAN = '''def _cmd_files_scan_sync(root: Path) -> Tuple[List, List, List, int]:
    """
    🆕 v9.7.37 FIX-FILES-NOIMPORT-V9737: قراءة فقط — بلا importlib.
    الإصدار السابق (v1.3.8) كان يستورد كل وحدات المشروع داخل thread:
    أي SystemExit عند الاستيراد يقتل العملية كلها (asyncio Task يعيد
    رمي BaseException)، وأي انسداد يعطّل worker نهائياً. الآن: قراءة
    أول 8KB من كل ملف + استخراج الإصدار من docstring عبر
    _audit_extract_version (نفس أسلوب /audit) — صفر استيراد.
    """
    py_files: List[Path] = []
    try:
        for py_file in root.rglob("*.py"):
            try:
                parts = py_file.relative_to(root).parts
            except ValueError:
                continue
            if any(p in _EXCLUDED_DIRS for p in parts[:-1]):
                continue
            if py_file.name in _SKIP_FILENAMES:
                continue
            py_files.append(py_file)
            if len(py_files) >= _MAX_FILES_SCAN:
                logger.warning(
                    "cmd_files: reached %d files, truncating",
                    _MAX_FILES_SCAN,
                )
                break
    except Exception as e:
        logger.warning(f"_cmd_files_scan_sync rglob: {e}")

    py_files.sort(key=lambda p: str(p.relative_to(root)).lower())

    loaded: List[Dict[str, Any]] = []
    no_version: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []

    for py_file in py_files:
        try:
            rel = py_file.relative_to(root)
            with open(py_file, "r", encoding="utf-8", errors="replace") as fh:
                head = fh.read(8192)
            ver = _audit_extract_version(head)
            if ver:
                loaded.append({
                    "name": str(rel),
                    "version": str(ver),
                })
            else:
                no_version.append({"name": str(rel)})
        except Exception as e:
            failed.append({
                "name": str(py_file),
                "reason": f"{type(e).__name__}: {str(e)[:80]}",
            })

    return loaded, no_version, failed, len(py_files)'''

OLD_L1 = '''        lines.append(f"✅ محمّل بإصدار: <b>{len(loaded)}</b>")'''
NEW_L1 = '''        lines.append(f"✅ بإصدار: <b>{len(loaded)}</b>")'''

OLD_L2 = '''        lines.append(f"🟡 محمّل بلا إصدار: <b>{len(no_version)}</b>")'''
NEW_L2 = '''        lines.append(f"🟡 بلا إصدار: <b>{len(no_version)}</b>")'''

OLD_L3 = '''        lines.append(f"❌ فشل الاستيراد: <b>{len(failed)}</b>")'''
NEW_L3 = '''        lines.append(f"❌ فشل القراءة: <b>{len(failed)}</b>")'''

OLD_L4 = '''            lines.append(f"<b>❌ فشل الاستيراد ({len(failed)}):</b>")'''
NEW_L4 = '''            lines.append(f"<b>❌ فشل القراءة ({len(failed)}):</b>")'''


def _apply(src: str) -> str:
    patches = [
        ('scan-sync', OLD_SCAN, NEW_SCAN),
        ('label-loaded', OLD_L1, NEW_L1),
        ('label-noversion', OLD_L2, NEW_L2),
        ('label-failed-count', OLD_L3, NEW_L3),
        ('label-failed-header', OLD_L4, NEW_L4),
    ]
    for name, old, new in patches:
        count = src.count(old)
        if count != 1:
            raise SystemExit(
                '[fix_files_noimport_v9737] FAIL: مقطع %s ظهر %d مرة '
                '(المطلوب 1) — تخطي الكتابة حفاظاً على الملف.' % (name, count))
        src = src.replace(old, new)
    return src


def main() -> int:
    if not os.path.isfile(TARGET):
        print('[fix_files_noimport_v9737] target غير موجود:', TARGET)
        return 1

    with open(TARGET, 'r', encoding='utf-8') as fh:
        src = fh.read()

    if IDEMPOTENCY_MARKER in src:
        print('[fix_files_noimport_v9737] الرقعة مطبقة سلفاً — تخطٍ (idempotent).')
        return 0

    patched = _apply(src)

    # فحص ذاتي: لا شرطة مائلة عكسية في أي مقطع مُدرَج
    for label, blob in (
        ('NEW_SCAN', NEW_SCAN),
        ('NEW_L1', NEW_L1),
        ('NEW_L2', NEW_L2),
        ('NEW_L3', NEW_L3),
        ('NEW_L4', NEW_L4),
    ):
        if chr(92) in blob:
            print('[fix_files_noimport_v9737] FAIL: backslash في', label)
            return 1

    with open(TARGET, 'w', encoding='utf-8') as fh:
        fh.write(patched)

    # ترجمة فورية للتأكد من سلامة التركيب
    import py_compile
    try:
        py_compile.compile(TARGET, doraise=True)
    except py_compile.PyCompileError as exc:
        # أعد الملف الأصلي إن فشلت الترجمة (سلامة أولاً)
        with open(TARGET, 'w', encoding='utf-8') as fh:
            fh.write(src)
        print('[fix_files_noimport_v9737] FAIL: الترجمة فشلت — استعادة الأصل:', exc)
        return 1

    print('[fix_files_noimport_v9737] ✅ نجح: /files يقرأ الملفات فقط '
          '(بلا importlib) — v9.7.37 FIX-FILES-NOIMPORT.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
