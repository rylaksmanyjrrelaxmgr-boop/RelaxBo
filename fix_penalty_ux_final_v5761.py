#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_penalty_ux_final_v5761.py -- v5.7.61

FIX-PENALTY-UX-FINAL: توحيد كل مسارات العقوبات.
يجمع v5.7.59 + v5.7.60 بـ patterns مرنة + indentation-aware.

5 مسارات: auto_penalty, warn_penalty, delete_penalty, antiflood, night.
Idempotent. AST parse. No breaking changes.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers/callback_security.py")
FLAG = "FIX-PENALTY-UX-FINAL-V5761"

_TOAST_DICT = """{
                    'mute': '✅ تم تعيين الكتم', 'ban': '✅ تم تعيين الحظر',
                    'kick': '✅ تم تعيين الطرد', 'restrict': '✅ تم تعيين التقييد',
                    'none': '✅ تم إلغاء العقوبة',
                }"""


def replace_refresh_with_toast(content, penalty_var, re_render, db_field):
    """Find _refresh_security_view after a specific DB update and replace."""
    marker = f"{db_field}={penalty_var}"
    idx = content.find(marker)
    if idx < 0:
        return content, False
    window = content[idx:idx+600]
    refresh_pattern = "await SecurityCallbacks._refresh_security_view("
    refresh_idx = window.find(refresh_pattern)
    if refresh_idx < 0:
        return content, False
    line_start = window.rfind('\n', 0, refresh_idx) + 1
    indent = window[line_start:refresh_idx]
    call_end = window.find(')', refresh_idx + len(refresh_pattern))
    if call_end < 0:
        return content, False
    new_block = f"""{indent}try:
{indent}    await query.answer(
{indent}        _penalty_toast.get({penalty_var}, '✅'),
{indent}        show_alert=False)
{indent}except Exception:
{indent}    pass
{indent}{re_render}"""
    new_block = f"{indent}_penalty_toast = {_TOAST_DICT}\n{new_block}"
    abs_start = idx + line_start
    abs_end = idx + call_end + 1
    content = content[:abs_start] + new_block + content[abs_end:]
    return content, True


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود")
        return 1
    content = FILE.read_text(encoding="utf-8")
    if FLAG in content:
        print(f"✅ SKIP: {FLAG} already applied")
        return 0
    applied = 0
    if 'def _show_penalty_types(update, context, query, chat_id, lang):' in content:
        content = content.replace('def _show_penalty_types(update, context, query, chat_id, lang):', 'def _show_penalty_types(update, context, query, chat_id, lang,\n                                  current_penalty=None):\n        _mk = lambda p: ("✅ " if p == (current_penalty or "") else "")', 1)
        content = content.replace("await _trans('ban_btn', lang, \"🚫\"),\n                callback_data=f\"sec_penalty_ban:", "_mk('ban') + await _trans('ban_btn', lang, \"🚫\"),\n                callback_data=f\"sec_penalty_ban:", 1)
        content = content.replace("await _trans('mute_btn', lang, \"🔇\"),\n                callback_data=f\"sec_penalty_mute:", "_mk('mute') + await _trans('mute_btn', lang, \"🔇\"),\n                callback_data=f\"sec_penalty_mute:", 1)
        applied += 1; print("  ✅ _show_penalty_types + marker")
    else:
        print("  ⏭️  _show_penalty_types already modified")
    if 'def _show_penalty_type_selection(update, context, query, chat_id,\n                                            lang, setting_key):' in content:
        content = content.replace('def _show_penalty_type_selection(update, context, query, chat_id,\n                                            lang, setting_key):', 'def _show_penalty_type_selection(update, context, query, chat_id,\n                                            lang, setting_key,\n                                            current_penalty=None):\n        _mk = lambda p: ("✅ " if p == (current_penalty or "") else "")', 1)
        content = content.replace("(await _trans('mute_btn', lang, \"🔇\"), \"mute\")", "(_mk('mute') + await _trans('mute_btn', lang, \"🔇\"), \"mute\")", 1)
        content = content.replace("(await _trans('ban_btn', lang, \"🚫\"), \"ban\")", "(_mk('ban') + await _trans('ban_btn', lang, \"🚫\"), \"ban\")", 1)
        applied += 1; print("  ✅ _show_penalty_type_selection + marker")
    else:
        print("  ⏭️  _show_penalty_type_selection already modified")
    if 'def _show_warn_penalty_types(update, context, query, chat_id, lang):' in content:
        content = content.replace('def _show_warn_penalty_types(update, context, query, chat_id, lang):', 'def _show_warn_penalty_types(update, context, query, chat_id, lang,\n                                      current_penalty=None):\n        _mk = lambda p: ("✅ " if p == (current_penalty or "") else "")', 1)
        content = content.replace("await _trans('ban_btn', lang, \"🚫\"),\n                callback_data=f\"set_warn_penalty:ban:", "_mk('ban') + await _trans('ban_btn', lang, \"🚫\"),\n                callback_data=f\"set_warn_penalty:ban:", 1)
        applied += 1; print("  ✅ _show_warn_penalty_types + marker")
    else:
        print("  ⏭️  _show_warn_penalty_types already modified")
    flows = [
        ("auto_penalty", "action", "await SecurityCallbacks._show_penalty_types(\n                    update, context, query, chat_id, lang,\n                    current_penalty=action)"),
        ("warn_penalty", "penalty_type", "await SecurityCallbacks._show_warn_penalty_types(\n                update, context, query, chat_id, lang,\n                current_penalty=penalty_type)"),
        ("delete_penalty", "penalty_type", "await SecurityCallbacks._show_penalty_durations(\n                update, context, query, chat_id, lang,\n                penalty_type='delete_penalty')"),
        ("antiflood_penalty", "penalty_type", "await SecurityCallbacks._show_penalty_type_selection(\n                    update, context, query, chat_id, lang,\n                    'antiflood_penalty',\n                    current_penalty=penalty_type)"),
        ("night_mode_action", "action_type", "await SecurityCallbacks._show_penalty_type_selection(\n                    update, context, query, chat_id, lang,\n                    'night_action',\n                    current_penalty=action_type)"),
    ]
    for db_field, var_name, re_render in flows:
        content, success = replace_refresh_with_toast(content, var_name, re_render, db_field)
        if success:
            applied += 1; print(f"  ✅ {db_field} → toast + stay")
        else:
            print(f"  ⏭️  {db_field} already fixed or not found")
    try:
        ast.parse(content, filename=str(FILE))
    except SyntaxError as e:
        print(f"❌ Syntax error: {e}"); return 1
    content += f"\n# {FLAG}\n"
    FILE.write_text(content, encoding="utf-8")
    print(f"\n✅ Applied {FLAG} ({applied} edits)"); return 0


if __name__ == "__main__":
    sys.exit(main())
