#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_penalty_ux_v5759.py -- v5.7.59

FIX-PENALTY-UX-V5759: تحسين تجربة المستخدم عند اختيار العقوبة.

المشكلة:
  عندما يضغط المستخدم على زر "كتم" (أو حظر/طرد/تقييد) في صفحة
  اختيار العقوبة، البوت يرجعه لقائمة الإعدادات الكاملة (49 زر).
  المستخدم يشعر بالضياع و"القفز" المفاجئ.

الحل:
  1. إظهار toast فوري (✅ تم تعيين الكتم) عبر query.answer()
  2. البقاء في نفس صفحة اختيار العقوبة (بدل القفز للإعدادات)
  3. وضع علامة ✅ بجانب العقوبة المختارة حالياً
  4. المستخدم يضغط "رجوع" بنفسه عندما يكون جاهزاً

التغييرات (2 تعديلات في handlers/callback_security.py):
  EDIT 1: تعديل _show_penalty_types لتقبل current_penalty وتميزه بـ ✅
  EDIT 2: تعديل معالج sec_penalty_ لإظهار toast + البقاء في الصفحة

Idempotent: يكتشف FLAG فيتخطّى.
Safe: AST parse بعد كل تعديل.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers/callback_security.py")
FLAG = "FIX-PENALTY-UX-V5759"

# =============================================================================
# EDIT 1: Modify _show_penalty_types to accept current_penalty and mark it
# =============================================================================
OLD_1 = """    @staticmethod
    async def _show_penalty_types(update, context, query, chat_id, lang):
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(await _trans('ban_btn', lang, "🚫"),
                callback_data=f"sec_penalty_ban:{chat_id}"),
             InlineKeyboardButton(await _trans('mute_btn', lang, "🔇"),
                callback_data=f"sec_penalty_mute:{chat_id}")],
            [InlineKeyboardButton(await _trans('kick_btn', lang, "👢"),
                callback_data=f"sec_penalty_kick:{chat_id}"),
             InlineKeyboardButton(await _trans('restrict_btn', lang, "🔒"),
                callback_data=f"sec_penalty_restrict:{chat_id}")],
            [InlineKeyboardButton(await _trans('no_penalty_btn', lang, "🚫"),
                callback_data=f"sec_penalty_none:{chat_id}")],
            [InlineKeyboardButton(KeyboardFactory.get_text("back", lang),
                callback_data=f"{CB.GRP_SET}:{chat_id}")]])
        await _safe_edit(query,
            await _trans('choose_penalty_type', lang, "🚫"),
            reply_markup=kb, bot=context.bot)"""

NEW_1 = """    @staticmethod
    async def _show_penalty_types(update, context, query, chat_id, lang,
                                  current_penalty=None):
        # 🆕 v5.7.59 FIX-PENALTY-UX: mark current selection with ✅
        _penalty_labels_ar = {
            'mute': '🔇 كتم', 'ban': '🚫 حظر', 'kick': '👢 طرد',
            'restrict': '🔒 تقييد', 'none': '⛔ بدون عقوبة',
        }
        _cur = current_penalty or ''
        _cur_label = _penalty_labels_ar.get(_cur, '')
        _header = (await _trans('choose_penalty_type', lang, "🚫"))
        if _cur_label:
            _header += f"\n\n✅ الحالي: {_cur_label}"
        _mk = lambda ptype: ("✅ " if ptype == _cur else "")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(_mk('ban') + await _trans('ban_btn', lang, "🚫"),
                callback_data=f"sec_penalty_ban:{chat_id}"),
             InlineKeyboardButton(_mk('mute') + await _trans('mute_btn', lang, "🔇"),
                callback_data=f"sec_penalty_mute:{chat_id}")],
            [InlineKeyboardButton(_mk('kick') + await _trans('kick_btn', lang, "👢"),
                callback_data=f"sec_penalty_kick:{chat_id}"),
             InlineKeyboardButton(_mk('restrict') + await _trans('restrict_btn', lang, "🔒"),
                callback_data=f"sec_penalty_restrict:{chat_id}")],
            [InlineKeyboardButton(_mk('none') + await _trans('no_penalty_btn', lang, "🚫"),
                callback_data=f"sec_penalty_none:{chat_id}")],
            [InlineKeyboardButton(KeyboardFactory.get_text("back", lang),
                callback_data=f"{CB.GRP_SET}:{chat_id}")]])
        await _safe_edit(query, _header,
            reply_markup=kb, bot=context.bot)"""

# =============================================================================
# EDIT 2: Modify sec_penalty_ handler to add toast + stay in penalty menu
# =============================================================================
OLD_2 = """            if action in _get_valid_penalty_types():
                await DB.update_security_settings(chat_id,
                    auto_penalty=action)
                await SecurityCallbacks._invalidate_security_settings_cache(
                    chat_id
                )
                await SecurityCallbacks._refresh_security_view(
                    query, context, chat_id, lang)
            else:"""

NEW_2 = """            if action in _get_valid_penalty_types():
                await DB.update_security_settings(chat_id,
                    auto_penalty=action)
                await SecurityCallbacks._invalidate_security_settings_cache(
                    chat_id
                )
                # 🆕 v5.7.59 FIX-PENALTY-UX: toast + stay in penalty menu
                _penalty_toast = {
                    'mute': '✅ تم تعيين الكتم',
                    'ban': '✅ تم تعيين الحظر',
                    'kick': '✅ تم تعيين الطرد',
                    'restrict': '✅ تم تعيين التقييد',
                    'none': '✅ تم إلغاء العقوبة',
                }
                try:
                    await query.answer(
                        _penalty_toast.get(action, '✅'),
                        show_alert=False)
                except Exception:
                    pass
                await SecurityCallbacks._show_penalty_types(
                    update, context, query, chat_id, lang,
                    current_penalty=action)
            else:"""

EDITS = [
    ("penalty menu with selection marker", OLD_1, NEW_1),
    ("handler toast + stay in menu", OLD_2, NEW_2),
]


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود في cwd")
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
            print(f"  ✅ Applied: {label}")
        elif new_str in content:
            skipped += 1
            print(f"  ⏭️  Already applied: {label}")
        else:
            print(f"  ⚠️ Pattern not found: {label}")
            print(f"     Expected (first 80 chars): {repr(old_str[:80])}")
            continue

        try:
            ast.parse(content, filename=str(FILE))
        except SyntaxError as e:
            print(f"  ❌ Syntax error after {label}: {e}")
            return 1

    if applied == 0 and skipped == 0:
        print(f"❌ No edits applied")
        return 1

    try:
        ast.parse(content, filename=str(FILE))
    except SyntaxError as e:
        print(f"❌ Final syntax error: {e}")
        return 1

    content += f"\n# {FLAG}\n"
    FILE.write_text(content, encoding="utf-8")

    print(f"✅ Applied {FLAG}")
    print(f"   Edits: {applied}, skipped: {skipped}")
    print(f"   Verified: AST parse OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
