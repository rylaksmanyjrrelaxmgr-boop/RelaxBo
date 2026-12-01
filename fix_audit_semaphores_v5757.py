#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_audit_semaphores_v5757.py -- v5.7.57

FIX-AUDIT-SEMAPHORES-V5757: استعادة _AUDIT_SEMAPHORE_LIMIT و
_AUDIT_EXECUTOR_MAX_WORKERS التي حُذفت بالغلط في v5.7.48.

المشكلة:
  fix_ratelimiter_leak_v5748.py (v5.7.48) استبدل كتلة الـaudit executor
  بـ lazy initialization. الكتلة القديمة كانت تحتوي على:

    _AUDIT_EXECUTOR_MAX_WORKERS = 2
    _AUDIT_SEMAPHORE_LIMIT = 2

  الكتلة الجديدة (lazy) لم تُعدّ تعرّف هذي المتغيّرات. النتيجة:
    NameError: name '_AUDIT_SEMAPHORE_LIMIT' is not defined
  عند تشغيل /audit (sem = asyncio.Semaphore(_AUDIT_SEMAPHORE_LIMIT)).

الحل:
  إضافة المتغيّرات قبل def _get_audit_executor() مباشرة.

التشغيل: AFTER fix_ratelimiter_leak_v5748.py في Dockerfile.

Idempotent: يكتشف FLAG فيتخطّى.
Safe: AST parse بعد التعديل.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers_analytics.py")
FLAG = "FIX-AUDIT-SEMAPHORES-V5757"

# =============================================================================
# The pattern to match — the lazy pool output from v5.7.48
# We need to insert the missing variables BEFORE _get_audit_executor()
# =============================================================================
OLD = """_AUDIT_EXECUTOR = None
_AUDIT_EXECUTOR_TYPE = "uninitialized"


def _get_audit_executor() -> concurrent.futures.Executor:"""

NEW = """_AUDIT_EXECUTOR = None
_AUDIT_EXECUTOR_TYPE = "uninitialized"

# 🆕 v5.7.57 FIX-AUDIT-SEMAPHORES: restore variables deleted by v5.7.48
# lazy pool replacement. Without these, /audit crashes with NameError.
_AUDIT_EXECUTOR_MAX_WORKERS = 2
_AUDIT_SEMAPHORE_LIMIT = 2


def _get_audit_executor() -> concurrent.futures.Executor:"""


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود في cwd")
        return 1

    content = FILE.read_text(encoding="utf-8")

    # Idempotency check
    if FLAG in content:
        print(f"✅ SKIP: {FLAG} already applied")
        return 0

    # Check if variables already exist (maybe fixed manually)
    if "_AUDIT_SEMAPHORE_LIMIT = " in content and "_AUDIT_EXECUTOR_MAX_WORKERS = " in content:
        print(f"✅ SKIP: variables already defined (maybe fixed manually)")
        return 0

    # Check if the lazy pool pattern exists
    if OLD not in content:
        print(f"⚠️ Pattern not found in {FILE}")
        print("   Expected the lazy pool block from v5.7.48:")
        print(f"   {repr(OLD[:80])}")
        # Maybe the pool isn't lazy yet (v5.7.48 didn't run)
        # In that case, variables are still in the original block
        if "_AUDIT_SEMAPHORE_LIMIT" in content:
            print("   _AUDIT_SEMAPHORE_LIMIT found elsewhere — no action needed")
            return 0
        print("   ❌ _AUDIT_SEMAPHORE_LIMIT not found anywhere — manual fix needed")
        return 1

    # Apply replacement
    content = content.replace(OLD, NEW, 1)

    # Verify syntax
    try:
        ast.parse(content, filename=str(FILE))
    except SyntaxError as e:
        print(f"❌ Syntax error after replacement: {e}")
        return 1

    # Add FLAG
    content += f"\n# {FLAG}\n"

    # Write back
    FILE.write_text(content, encoding="utf-8")

    print(f"✅ Applied {FLAG}")
    print(f"   File: {FILE}")
    print(f"   Added: _AUDIT_EXECUTOR_MAX_WORKERS = 2")
    print(f"   Added: _AUDIT_SEMAPHORE_LIMIT = 2")
    print(f"   Verified: AST parse OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
