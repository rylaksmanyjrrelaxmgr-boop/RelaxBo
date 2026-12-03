#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_penalty_type_v5767.py -- v5.7.67

FIX-PENALTY-TYPE-V5767: إصلاح NameError: penalty_type is not defined

المشكلة:
  _penalty_branch() يستخدم penalty_type و duration_seconds لكنهما
  لا يُسندان أبداً في _delete_and_warn(). دالة _resolve_penalty موجودة
  لكن لا تُستدعى. النتيجة:
    - violation_count=5 لكن لا كتم/حظر
    - "if not penalty_type:" → NameError → except يبتلعها → لا عقوبة

الحل:
  إضافة _resolve_penalty(chat_id, violation_type, settings) قبل _warn_branch.
  الدالة تُرجع (penalty_type, duration_seconds) من DB.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers/handlers_message.py")
FLAG = "FIX-PENALTY-TYPE-V5767"

OLD = """        # 🆕 v5.7.50 FIX-VIOLATION-COUNT: اجلب violation_count من DB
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
        # 🆕 v5.7.31 PERF-WARN-PARALLEL:"""

NEW = """        # 🆕 v5.7.50 FIX-VIOLATION-COUNT: اجلب violation_count من DB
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

        # 🆕 v5.7.67 FIX-PENALTY-TYPE: اجلب penalty_type و duration_seconds
        # من DB. كانا مفقودين → NameError في _penalty_branch → لا كتم/حظر.
        try:
            penalty_type, duration_seconds = await MessageHandlers._resolve_penalty(
                chat_id, violation_type, settings)
        except Exception as _rp_err:
            logger.warning(
                "⚠️ _resolve_penalty failed: %s", _rp_err)
            penalty_type, duration_seconds = None, 0

        # ═════════════════════════════════════════════════════════════
        # 🆕 v5.7.31 PERF-WARN-PARALLEL:"""


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود")
        return 1

    content = FILE.read_text(encoding="utf-8")

    if FLAG in content:
        print(f"✅ SKIP: {FLAG} already applied")
        return 0

    if OLD not in content:
        if "FIX-PENALTY-TYPE" in content:
            print(f"✅ SKIP: {FLAG} already applied (marker found)")
            return 0
        print(f"⚠️ Pattern not found")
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
    print(f"   Change: added _resolve_penalty() call before _warn_branch")
    print(f"   Verified: AST parse OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
