#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_resolve_penalty_call_v5782.py -- v5.7.82

FIX: _resolve_penalty() غير مستدعى في _delete_and_warn

المشكلة:
  _penalty_branch() يستخدم penalty_type و duration_seconds لكنهما
  لا يُسندان أبداً في _delete_and_warn(). سكربت v5.7.67 الذي كان
  يضيف _resolve_penalty() حُذف بواسطة المالك (cleanup orphaned).

  النتيجة:
    - penalty_type غير معرَّف → NameError
    - except Exception يبتلع الخطأ بصمت
    - العقوبة لا تُطبَّق أبداً

الحل:
  إضافة استدعاء _resolve_penalty() قبل _warn_branch و _penalty_branch.
"""
import ast
import sys
from pathlib import Path

FILE = Path("handlers/handlers_message.py")
FLAG = "FIX-RESOLVE-PENALTY-CALL-V5782"

OLD = """            violation_count = 1

        # ═════════════════════════════════════════════════════════════
        # 🆕 v5.7.31 PERF-WARN-PARALLEL:"""

NEW = """            violation_count = 1

        # 🆕 v5.7.82 FIX: اجلب penalty_type و duration_seconds من DB
        # _resolve_penalty() لم يكن مستدعىً → penalty_type غير معرَّف
        # → NameError في _penalty_branch → العقوبة لا تُطبَّق أبداً
        try:
            penalty_type, duration_seconds = await MessageHandlers._resolve_penalty(
                chat_id, violation_type, settings)
        except Exception as _rp_err:
            logger.warning("⚠️ _resolve_penalty failed: %s", _rp_err)
            penalty_type, duration_seconds = None, 0

        # ═════════════════════════════════════════════════════════════
        # 🆕 v5.7.31 PERF-WARN-PARALLEL:"""


def main():
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود")
        return 1

    content = FILE.read_text(encoding="utf-8")

    if FLAG in content:
        print(f"✅ SKIP: {FLAG} already applied")
        return 0

    if "penalty_type, duration_seconds = await MessageHandlers._resolve_penalty" in content:
        print(f"✅ SKIP: _resolve_penalty call already exists")
        return 0

    if OLD not in content:
        print("⚠️ Pattern not found")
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
    print(f"   Added: penalty_type, duration_seconds = await _resolve_penalty(...)")
    print(f"   Verified: AST parse OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
