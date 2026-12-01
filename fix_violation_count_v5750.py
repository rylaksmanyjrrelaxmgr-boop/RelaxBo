#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_violation_count_v5750.py -- v5.7.50

FIX-VIOLATION-COUNT-V5750: إصلاح NameError: violation_count is not defined

المشكلة:
  _warn_branch() يستخدم violation_count لكن المتغيّر لا يُسند أبداً في
  _delete_and_warn(). التعليق يقول "متاح من gather سابق" لكن لا يوجد
  gather سابق. النتيجة:
    ⚠️ warn_branch failed: name 'violation_count' is not defined
  → التحذير لا يُرسل → "التحذيرات لا تعمل في المجموعات"

  هذا الخطأ كان مخفياً (except Exception: pass) حتى كشفه v5.7.49.

الحل:
  إضافة DB.increment_violation_count(user_id, chat_id) قبل _warn_branch.
  الدالة تُرجع العدد الجديد بعد الزيادة (int)، مع reset تلقائي بعد 24h.

Idempotent: يكتشف FLAG فيتخطّى.
Safe: AST parse بعد التعديل.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers/handlers_message.py")
FLAG = "FIX-VIOLATION-COUNT-V5750"

OLD = '''        user_name = escape(first_name or "User")

        # ═════════════════════════════════════════════════════════════
        # 🆕 v5.7.31 PERF-WARN-PARALLEL:'''

NEW = '''        user_name = escape(first_name or "User")

        # 🆕 v5.7.50 FIX-VIOLATION-COUNT: اجلب violation_count من DB
        # قبل _warn_branch و _penalty_branch. كان مفقوداً → NameError.
        try:
            violation_count = await DB.increment_violation_count(
                user_id, chat_id)
            if not violation_count:
                violation_count = 1
        except Exception as _vc_err:
            logger.warning(
                "⚠️ increment_violation_count failed: %s", _vc_err)
            violation_count = 1

        # ═════════════════════════════════════════════════════════════
        # 🆕 v5.7.31 PERF-WARN-PARALLEL:'''


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود")
        return 1

    content = FILE.read_text(encoding="utf-8")

    if FLAG in content:
        print(f"✅ SKIP: {FLAG} already applied")
        return 0

    if OLD not in content:
        if "FIX-VIOLATION-COUNT" in content:
            print(f"✅ SKIP: {FLAG} already applied (marker found)")
            return 0
        print(f"⚠️ Pattern not found in {FILE}")
        lines = content.splitlines()
        for i, line in enumerate(lines):
            if "user_name = escape" in line:
                for j in range(i, min(i+10, len(lines))):
                    print(f"  {j+1}: {lines[j]}")
                break
        return 1

    new_content = content.replace(OLD, NEW, 1)

    try:
        ast.parse(new_content, filename=str(FILE))
    except SyntaxError as e:
        print(f"❌ Syntax error: {e}")
        return 1

    new_content += f"\n# {FLAG}\n"
    FILE.write_text(new_content, encoding="utf-8")

    print(f"✅ Applied {FLAG}")
    print(f"   Change: added DB.increment_violation_count before _warn_branch")
    print(f"   Verified: AST parse OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
