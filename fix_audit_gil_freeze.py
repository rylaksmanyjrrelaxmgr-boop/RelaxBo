#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_audit_gil_freeze.py -- v5.7.45

FIX-AUDIT-GIL-FREEZE: استبدال ThreadPoolExecutor بـ ProcessPoolExecutor
في _AUDIT_EXECUTOR لمنع تجمّد البوت أثناء /audit.

المشكلة:
  _AUDIT_EXECUTOR = ThreadPoolExecutor(max_workers=2) يُشغّل CPU-bound work
  (ast.parse + 13 regex finditer + 3 AST walks + 16 regex searches) في خيوط
  تحجز GIL لمدد 200-500ms متواصلة لكل ملف كبير. هذا يُجوّع event loop
  الرئيسي ويمنعه من معالجة أي update جديد → البوت "صامت" حتى ينتهي الفحص.

  دليل مباشر من الكود: المُطوّرون أضافوا _gil_lag_monitor بعتبة 1000ms
  (bot.py:939) لرصد هذه المشكلة تحديداً.

الحل:
  استبدال ThreadPoolExecutor بـ ProcessPoolExecutor(max_workers=2).
  كل عملية ابن لها GIL مستقل تماماً → event loop لم يعد يُنافَس.
  على Linux/Docker، الـ fork method يَرث الكائنات module-level
  (_AUDIT_PATTERNS, _ASTAuditor, _DECLARED_FIXES_V5713) تلقائياً.

  fallback: لو فشل إنشاء ProcessPoolExecutor (نادر)، يُعاد إلى ThreadPool.

البيانات:
  _audit_file_sync(path: Path) -> _AuditReport — دالة نقية (file I/O + AST + regex)
  لا تستدعي DB، لا async، لا شبكة.
  _AuditReport و _AuditFinding dataclasses بحقول بسيطة (str/int/List[str]) → picklable.

الموقع: handlers_analytics.py:104-107

Idempotent: يكتشف ProcessPoolExecutor الموجود + FLAG فيتخطّى.
Safe: لا يُلمس bot.py ولا Dockerfile ولا أي ملف آخر.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers_analytics.py")
FLAG = "FIX-AUDIT-GIL-FREEZE-V5745"

# النمط القديم — يجب أن يطابق بالضبط ما في الملف
OLD = """_AUDIT_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=2,
    thread_name_prefix="audit-worker",
)
_AUDIT_EXECUTOR_MAX_WORKERS = 2
_AUDIT_SEMAPHORE_LIMIT = 2"""

# النمط الجديد — ProcessPoolExecutor + fallback إلى ThreadPool
NEW = """# 🆕 v5.7.45 FIX-AUDIT-GIL-FREEZE-V5745: ProcessPoolExecutor + fallback
# استبدال ThreadPoolExecutor (الذي يُجوّع GIL أثناء CPU-bound work في /audit)
# بـ ProcessPoolExecutor (GIL مستقل لكل عملية ابن).
# fallback إلى ThreadPool لو فشل إنشاء ProcessPool (نادر).
try:
    _AUDIT_EXECUTOR = concurrent.futures.ProcessPoolExecutor(max_workers=2)
    _AUDIT_EXECUTOR_TYPE = "process"
except Exception as _ppe_init_err:
    logger.warning(
        "⚠️ ProcessPoolExecutor init failed, falling back to ThreadPool: %s",
        _ppe_init_err,
    )
    _AUDIT_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
        max_workers=2,
        thread_name_prefix="audit-worker",
    )
    _AUDIT_EXECUTOR_TYPE = "thread-fallback"
_AUDIT_EXECUTOR_MAX_WORKERS = 2
_AUDIT_SEMAPHORE_LIMIT = 2"""


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود في cwd")
        return 1

    content = FILE.read_text(encoding="utf-8")

    # Check if already fixed (idempotency)
    if FLAG in content:
        # Also verify ProcessPoolExecutor is actually present
        if "ProcessPoolExecutor(max_workers=2" in content:
            print(f"✅ SKIP: {FLAG} already applied (ProcessPoolExecutor present)")
            return 0
        else:
            print(f"⚠️ FLAG found but ProcessPoolExecutor missing — inconsistent state")
            print("   Will attempt to re-apply.")

    # Check the old pattern exists
    if OLD not in content:
        print(f"⚠️ Old pattern not found in {FILE}")
        print("   Expected:")
        print(repr(OLD[:100]))
        # Maybe it was already partially modified
        if "ProcessPoolExecutor" in content:
            print("   ProcessPoolExecutor already present → treating as applied")
            return 0
        # Print what's actually around line 104
        lines = content.splitlines()
        for i, line in enumerate(lines[100:115], start=101):
            print(f"   {i}: {line}")
        return 1

    # Apply replacement
    new_content = content.replace(OLD, NEW, 1)

    # Verify syntax
    try:
        ast.parse(new_content, filename=str(FILE))
    except SyntaxError as e:
        print(f"❌ Syntax error after replacement: {e}")
        return 1

    # Write back
    FILE.write_text(new_content, encoding="utf-8")

    print(f"✅ Applied {FLAG}")
    print(f"   File: {FILE}")
    print(f"   Change: ThreadPoolExecutor → ProcessPoolExecutor + fallback")
    print(f"   Verified: AST parse OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
