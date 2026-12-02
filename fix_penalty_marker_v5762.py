#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_penalty_marker_v5762.py -- v5.7.62

FIX-PENALTY-MARKER: عند فتح صفحة العقوبات، اقرأ العقوبة الحالية
من DB ومرّرها كـ current_penalty لعرض علامة ✅.

المشكلة:
  v5.7.59-v5.7.61 تمرّر current_penalty فقط بعد SET. عند إعادة
  فتح الصفحة (رجوع ثم دخول)، current_penalty=None → ✅ تختفي.

الحل:
  عند فتح أي صفحة عقوبات، اقرأ الإعداد من DB ومرّره.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers/callback_security.py")
FLAG = "FIX-PENALTY-MARKER-V5762"

EDITS = [
    ("auto_penalty open",
     '''            if action == "penalty":
                await SecurityCallbacks._show_penalty_types(
                    update, context, query, chat_id, lang)
                return''',
     '''            if action == "penalty":
                _ps = await SecurityCallbacks._get_security_settings_cached(chat_id)
                await SecurityCallbacks._show_penalty_types(
                    update, context, query, chat_id, lang,
                    current_penalty=_ps.get("auto_penalty", ""))
                return'''),
    ("antiflood_penalty open",
     '''            if action == "antiflood_penalty":
                await SecurityCallbacks._show_penalty_type_selection(
                    update, context, query, chat_id, lang,
                    'antiflood_penalty')
                return''',
     '''            if action == "antiflood_penalty":
                _ps = await SecurityCallbacks._get_security_settings_cached(chat_id)
                await SecurityCallbacks._show_penalty_type_selection(
                    update, context, query, chat_id, lang,
                    'antiflood_penalty',
                    current_penalty=_ps.get("antiflood_penalty", ""))
                return'''),
    ("night_action open",
     '''            if action == "night_action":
                await SecurityCallbacks._show_penalty_type_selection(
                    update, context, query, chat_id, lang, 'night_action')
                return''',
     '''            if action == "night_action":
                _ps = await SecurityCallbacks._get_security_settings_cached(chat_id)
                await SecurityCallbacks._show_penalty_type_selection(
                    update, context, query, chat_id, lang, 'night_action',
                    current_penalty=_ps.get("night_mode_action", ""))
                return'''),
    ("violation_penalty open",
     '''            if action == "violation_penalty":
                await SecurityCallbacks._show_penalty_type_selection(
                    update, context, query, chat_id, lang,
                    'violation_penalty')
                return''',
     '''            if action == "violation_penalty":
                _ps = await SecurityCallbacks._get_security_settings_cached(chat_id)
                await SecurityCallbacks._show_penalty_type_selection(
                    update, context, query, chat_id, lang,
                    'violation_penalty',
                    current_penalty=_ps.get("violation_penalty", ""))
                return'''),
    ("warn_penalty open",
     '''            await SecurityCallbacks._show_warn_penalty_types(
                update, context, query, chat_id, lang)
            return True''',
     '''            _ps = await SecurityCallbacks._get_security_settings_cached(chat_id)
            await SecurityCallbacks._show_warn_penalty_types(
                update, context, query, chat_id, lang,
                current_penalty=_ps.get("warn_penalty", ""))
            return True'''),
    ("antiflood_penalty handler open",
     '''            await SecurityCallbacks._show_penalty_type_selection(
                update, context, query, chat_id, lang, 'antiflood_penalty')
            return True''',
     '''            _ps = await SecurityCallbacks._get_security_settings_cached(chat_id)
            await SecurityCallbacks._show_penalty_type_selection(
                update, context, query, chat_id, lang, 'antiflood_penalty',
                current_penalty=_ps.get("antiflood_penalty", ""))
            return True'''),
    ("night_action handler open",
     '''            await SecurityCallbacks._show_penalty_type_selection(
                update, context, query, chat_id, lang, 'night_action')
            return True''',
     '''            _ps = await SecurityCallbacks._get_security_settings_cached(chat_id)
            await SecurityCallbacks._show_penalty_type_selection(
                update, context, query, chat_id, lang, 'night_action',
                current_penalty=_ps.get("night_mode_action", ""))
            return True'''),
]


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
        if old_str in content:
            content = content.replace(old_str, new_str, 1)
            applied += 1
            print(f"  ✅ {label}")
        elif new_str[:50] in content:
            skipped += 1
            print(f"  ⏭️  {label} (already applied)")
        else:
            print(f"  ⚠️ {label} (pattern not found)")
        try:
            ast.parse(content, filename=str(FILE))
        except SyntaxError as e:
            print(f"  ❌ Syntax error: {e}"); return 1
    if applied == 0 and skipped == 0:
        print("❌ No edits applied"); return 1
    try:
        ast.parse(content, filename=str(FILE))
    except SyntaxError as e:
        print(f"❌ Final syntax error: {e}"); return 1
    content += f"\n# {FLAG}\n"
    FILE.write_text(content, encoding="utf-8")
    print(f"\n✅ Applied {FLAG} ({applied} edits, {skipped} skipped)"); return 0


if __name__ == "__main__":
    sys.exit(main())
