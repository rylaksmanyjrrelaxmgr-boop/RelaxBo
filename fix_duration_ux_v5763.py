#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_duration_ux_v5763.py -- v5.7.63

FIX-DURATION-UX: نفس إصلاح العقوبات لكن لمدد العقوبات.

المشكلة:
  عند اختيار مدة عقوبة (∞/30m/1h/1d/1w/10d/1mo)، البوت يقفز
  لقائمة الإعدادات الكاملة. وعند إعادة فتح صفحة المدد، ما فيه
  علامة ✅ على المدة المختارة.

الحل:
  1. toast فوري عند اختيار المدة
  2. البقاء في صفحة المدد
  3. ✅ على المدة الحالية (تُقرأ من DB عند فتح الصفحة)
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers/callback_security.py")
FLAG = "FIX-DURATION-UX-V5763"

OLD_1 = """    @staticmethod
    async def _show_penalty_durations(update, context, query, chat_id, lang,
                                       penalty_type='mute'):
        if penalty_type == 'kick':"""

NEW_1 = """    @staticmethod
    async def _show_penalty_durations(update, context, query, chat_id, lang,
                                       penalty_type='mute',
                                       current_duration=None):
        _cur_dur = current_duration
        _cur_dur_int = _coerce_int(_cur_dur) if _cur_dur is not None else -1
        if penalty_type == 'kick':"""

OLD_2 = """        kb = []
        for i in range(0, len(durations), 2):
            row = []
            name, secs = durations[i]
            row.append(InlineKeyboardButton(name,
                callback_data=f"set_duration:{penalty_type}:{chat_id}:{secs}"))
            if i + 1 < len(durations):
                name2, secs2 = durations[i + 1]
                row.append(InlineKeyboardButton(name2,
                    callback_data=f"set_duration:{penalty_type}:{chat_id}:{secs2}"))
            kb.append(row)"""

NEW_2 = """        kb = []
        for i in range(0, len(durations), 2):
            row = []
            name, secs = durations[i]
            _mk1 = "✅ " if secs == _cur_dur_int else ""
            row.append(InlineKeyboardButton(_mk1 + name,
                callback_data=f"set_duration:{penalty_type}:{chat_id}:{secs}"))
            if i + 1 < len(durations):
                name2, secs2 = durations[i + 1]
                _mk2 = "✅ " if secs2 == _cur_dur_int else ""
                row.append(InlineKeyboardButton(_mk2 + name2,
                    callback_data=f"set_duration:{penalty_type}:{chat_id}:{secs2}"))
            kb.append(row)"""

OLD_3 = """            await DB.update_security_settings(chat_id, **{col: duration})
            await SecurityCallbacks._invalidate_security_settings_cache(
                chat_id)
            await SecurityCallbacks._refresh_security_view(
                query, context, chat_id, lang)
            return True

        # ─── sec_set_del_penalty_duration ─────────────────────────"""

NEW_3 = """            await DB.update_security_settings(chat_id, **{col: duration})
            await SecurityCallbacks._invalidate_security_settings_cache(
                chat_id)
            _dur_labels = {0: '∞ دائم', 1800: '30 دقيقة', 3600: 'ساعة',
                86400: 'يوم', 604800: 'أسبوع', 864000: '10 أيام',
                2592000: 'شهر'}
            try:
                await query.answer(
                    f"✅ {_dur_labels.get(duration, str(duration))}",
                    show_alert=False)
            except Exception:
                pass
            await SecurityCallbacks._show_penalty_durations(
                update, context, query, chat_id, lang,
                penalty_type, current_duration=duration)
            return True

        # ─── sec_set_del_penalty_duration ─────────────────────────"""

OLD_4 = """                await SecurityCallbacks._show_penalty_durations(
                    update, context, query, chat_id, lang, action_type)
                return True

        # ─── sec_warn_penalty_duration ────────────────────────────"""

NEW_4 = """                _ps = await SecurityCallbacks._get_security_settings_cached(chat_id)
                _dur_col = _DURATION_COL_MAP.get(action_type, '')
                await SecurityCallbacks._show_penalty_durations(
                    update, context, query, chat_id, lang, action_type,
                    current_duration=_ps.get(_dur_col))
                return True

        # ─── sec_warn_penalty_duration ────────────────────────────"""

OLD_5 = """            await SecurityCallbacks._show_penalty_durations(
                update, context, query, chat_id, lang, 'warn_penalty')
            return True

        # ─── sec_warn_penalty ─────────────────────────────────────"""

NEW_5 = """            _ps = await SecurityCallbacks._get_security_settings_cached(chat_id)
            await SecurityCallbacks._show_penalty_durations(
                update, context, query, chat_id, lang, 'warn_penalty',
                current_duration=_ps.get('warn_penalty_duration'))
            return True

        # ─── sec_warn_penalty ─────────────────────────────────────"""

OLD_6 = """            await SecurityCallbacks._show_penalty_durations(
                update, context, query, chat_id, lang,
                penalty_type='delete_penalty')
            return True"""

NEW_6 = """            _ps = await SecurityCallbacks._get_security_settings_cached(chat_id)
            await SecurityCallbacks._show_penalty_durations(
                update, context, query, chat_id, lang,
                penalty_type='delete_penalty',
                current_duration=_ps.get('delete_penalty_duration'))
            return True"""

EDITS = [
    ("durations func + current_duration param", OLD_1, NEW_1),
    ("duration buttons + marker", OLD_2, NEW_2),
    ("set_duration handler toast+stay", OLD_3, NEW_3),
    ("sec_set_*_duration fetch from DB", OLD_4, NEW_4),
    ("sec_warn_penalty_duration fetch from DB", OLD_5, NEW_5),
    ("sec_set_del_penalty_duration fetch from DB", OLD_6, NEW_6),
]


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود"); return 1
    content = FILE.read_text(encoding="utf-8")
    if FLAG in content:
        print(f"✅ SKIP: {FLAG} already applied"); return 0
    applied = 0; skipped = 0
    for label, old_str, new_str in EDITS:
        if old_str in content:
            content = content.replace(old_str, new_str, 1)
            applied += 1; print(f"  ✅ {label}")
        elif new_str[:50] in content:
            skipped += 1; print(f"  ⏭️  {label} (already applied)")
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
