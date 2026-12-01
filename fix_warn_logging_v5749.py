#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_warn_logging_v5749.py -- v5.7.49

FIX-WARN-LOGGING-V5749: إضافة logging إلى نظام التحذيرات

المشكلة:
  _send_user_warning() يبتلع كل الأخطاء بصمت (except Exception: pass).
  لو فشل إرسال التحذير لأي سبب، لا يظهر شيء في السجلّات.
  _warn_branch يستخدم logger.debug (غير مرئي في INFO).

الحل:
  1. _send_user_warning: except Exception → logger.warning + success log
  2. _warn_branch: logger.debug → logger.warning

Idempotent: يكتشف FLAG فيتخطّى.
Safe: AST parse بعد كل تعديل.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers/handlers_message.py")
FLAG = "FIX-WARN-LOGGING-V5749"

OLD_1 = """            if sent_msg and getattr(sent_msg, 'message_id', None):
                _spawn_delete_after_delay(
                    context.bot, chat_id, sent_msg.message_id,
                    PENALTY_MESSAGE_DELETE_DELAY, context=context)
        except Exception:
            pass

    @staticmethod
    async def _resolve_penalty"""

NEW_1 = """            if sent_msg and getattr(sent_msg, 'message_id', None):
                _spawn_delete_after_delay(
                    context.bot, chat_id, sent_msg.message_id,
                    PENALTY_MESSAGE_DELETE_DELAY, context=context)
                logger.info(
                    "💬 WARNING sent | chat=%s violation=%s count=%s",
                    chat_id, violation_type, violation_count)
            else:
                logger.warning(
                    "⚠️ WARNING-SEND-EMPTY | chat=%s violation=%s — "
                    "safe_send returned None",
                    chat_id, violation_type)
        except Exception as _we:
            logger.warning(
                "⚠️ WARNING-SEND-FAILED | chat=%s violation=%s: %s",
                chat_id, violation_type, _we)

    @staticmethod
    async def _resolve_penalty"""

OLD_2 = """        async def _warn_branch():
            try:
                await MessageHandlers._send_user_warning(
                    context, chat_id, user_name, violation_type, lang,
                    violation_count)
            except Exception as _we:
                logger.debug("warn_branch: %s", _we)"""

NEW_2 = """        async def _warn_branch():
            try:
                await MessageHandlers._send_user_warning(
                    context, chat_id, user_name, violation_type, lang,
                    violation_count)
            except Exception as _we:
                logger.warning("⚠️ warn_branch failed: %s", _we)"""

EDITS = [
    ("_send_user_warning logging", OLD_1, NEW_1),
    ("_warn_branch debug→warning", OLD_2, NEW_2),
]

MARKERS = {
    "_send_user_warning logging": "WARNING sent",
    "_warn_branch debug→warning": "warn_branch failed",
}


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود")
        return 1

    content = FILE.read_text(encoding="utf-8")

    if FLAG in content:
        print(f"✅ SKIP: {FLAG} already applied")
        return 0

    applied = 0
    skipped = 0
    for label, old_str, new_str in EDITS:
        marker = MARKERS.get(label, new_str[:40])
        if old_str in content:
            content = content.replace(old_str, new_str, 1)
            applied += 1
            print(f"  ✅ Applied: {label}")
        elif marker in content:
            skipped += 1
            print(f"  ⏭️  Already applied: {label}")
        else:
            print(f"  ⚠️ Pattern not found: {label}")
            continue

        try:
            ast.parse(content, filename=str(FILE))
        except SyntaxError as e:
            print(f"  ❌ Syntax error after {label}: {e}")
            return 1

    if applied == 0 and skipped == 0:
        print(f"❌ No edits applied")
        return 1

    content += f"\n# {FLAG}\n"
    FILE.write_text(content, encoding="utf-8")

    print(f"✅ Applied {FLAG}")
    print(f"   Edits: {applied}, skipped: {skipped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
