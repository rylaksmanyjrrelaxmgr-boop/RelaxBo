#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_penalty_log_v5774.py -- v5.7.74

FIX-PENALTY-LOG: العقوبات تفشل بصمت — ما فيه log يوضح السبب.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers/handlers_message.py")
FLAG = "FIX-PENALTY-LOG-V5774"

OLD = """        success, msg = await apply_violation_penalty(
            update, context, chat_id, user_id,
            violation_type, penalty_type, duration_seconds, lang=lang)
        if not success:
            return"""

NEW = """        success, msg = await apply_violation_penalty(
            update, context, chat_id, user_id,
            violation_type, penalty_type, duration_seconds, lang=lang)
        if not success:
            # 🆕 v5.7.74 FIX-PENALTY-LOG: log WHY penalty failed
            logger.warning(
                "⚠️ PENALTY FAILED | chat=%s user=%s type=%s "
                "violation=%s reason=%s",
                chat_id, user_id, penalty_type,
                violation_type, str(msg)[:120])
            logger.warning(
                "💡 تأكد أن البوت مشرف في المجموعة مع صلاحية "
                "'تقييد المستخدمين' و'حظر المستخدمين'")
            return"""


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود")
        return 1
    content = FILE.read_text(encoding="utf-8")
    if FLAG in content:
        print(f"✅ SKIP: {FLAG} already applied")
        return 0
    if OLD not in content:
        if "PENALTY FAILED" in content:
            print("  Already has penalty failure logging")
            return 0
        print(f"⚠️ Pattern not found")
        return 1
    content = content.replace(OLD, NEW, 1)
    try:
        ast.parse(content, filename=str(FILE))
    except SyntaxError as e:
        print(f"❌ Syntax error: {e}")
        return 1
    content += f"\n# {FLAG}\n"
    FILE.write_text(content, encoding="utf-8")
    print(f"✅ Applied {FLAG}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
