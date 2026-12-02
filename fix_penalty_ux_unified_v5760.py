#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_penalty_ux_unified_v5760.py -- v5.7.60

FIX-PENALTY-UX-UNIFIED-V5760: توحيد تجربة اختيار العقوبات عبر كل القوائم.

المشكلة:
  في v5.7.59 أصلحنا sec_penalty_* (auto_penalty) بس. فيه 4 مسارات
  ثانية لنفس المشكلة:
    1. set_warn_penalty:*  (warn_penalty)
    2. sec_set_del_penalty:*:*  (delete_penalty)
    3. sec_set_antiflood_penalty:*:*  (antiflood)
    4. sec_set_night_action:*:*  (night_mode)

  كلها تستدعي _refresh_security_view بعد ضبط العقوبة → تقفز
  لقائمة الإعدادات الكاملة (49 زر) → المستخدم يضيع.

الحل:
  توحيد كل المسارات بنفس نمط v5.7.59:
    1. toast فوري (✅ تم تعيين الكتم)
    2. البقاء في صفحة اختيار العقوبة
    3. علامة ✅ على المختار

Idempotent. Safe (AST parse). No breaking changes.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers/callback_security.py")
FLAG = "FIX-PENALTY-UX-UNIFIED-V5760"

# =============================================================================
# EDIT 1: _show_penalty_type_selection + current_penalty + marker
# =============================================================================
OLD_1 = """    @staticmethod
    async def _show_penalty_type_selection(update, context, query, chat_id,
                                            lang, setting_key):
        penalty_types = [
            (await _trans('mute_btn', lang, "🔇"), "mute"),
            (await _trans('ban_btn', lang, "🚫"), "ban"),
            (await _trans('kick_btn', lang, "👢"), "kick"),
            (await _trans('restrict_btn', lang, "🔒"), "restrict"),
            (await _trans('no_penalty_btn', lang, "🚫"), "none")]
        kb = []
        for label, ptype in penalty_types:
            callback = f"sec_set_{setting_key}:{chat_id}:{ptype}"
            kb.append([InlineKeyboardButton(label, callback_data=callback)])"""

NEW_1 = """    @staticmethod
    async def _show_penalty_type_selection(update, context, query, chat_id,
                                            lang, setting_key,
                                            current_penalty=None):
        # 🆕 v5.7.60: mark current selection with ✅
        _cur = current_penalty or ''
        _mk = lambda ptype: ("✅ " if ptype == _cur else "")
        penalty_types = [
            (_mk('mute') + await _trans('mute_btn', lang, "🔇"), "mute"),
            (_mk('ban') + await _trans('ban_btn', lang, "🚫"), "ban"),
            (_mk('kick') + await _trans('kick_btn', lang, "👢"), "kick"),
            (_mk('restrict') + await _trans('restrict_btn', lang, "🔒"), "restrict"),
            (_mk('none') + await _trans('no_penalty_btn', lang, "🚫"), "none")]
        kb = []
        for label, ptype in penalty_types:
            callback = f"sec_set_{setting_key}:{chat_id}:{ptype}"
            kb.append([InlineKeyboardButton(label, callback_data=callback)])"""

# =============================================================================
# EDIT 2: _show_warn_penalty_types + current_penalty + marker
# =============================================================================
OLD_2 = """    @staticmethod
    async def _show_warn_penalty_types(update, context, query, chat_id, lang):
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(await _trans('ban_btn', lang, "🚫"),
                callback_data=f"set_warn_penalty:ban:{chat_id}"),
             InlineKeyboardButton(await _trans('mute_btn', lang, "🔇"),
                callback_data=f"set_warn_penalty:mute:{chat_id}")],
            [InlineKeyboardButton(await _trans('kick_btn', lang, "👢"),
                callback_data=f"set_warn_penalty:kick:{chat_id}"),
             InlineKeyboardButton(await _trans('restrict_btn', lang, "🔒"),
                callback_data=f"set_warn_penalty:restrict:{chat_id}")],
            [InlineKeyboardButton(KeyboardFactory.get_text("back", lang),
                callback_data=f"sec_warn:{chat_id}")]])
        await _safe_edit(query,
            await _trans('choose_warn_penalty', lang, "⚖️"),
            reply_markup=kb, bot=context.bot)"""

NEW_2 = """    @staticmethod
    async def _show_warn_penalty_types(update, context, query, chat_id, lang,
                                      current_penalty=None):
        # 🆕 v5.7.60: mark current selection with ✅
        _cur = current_penalty or ''
        _mk = lambda ptype: ("✅ " if ptype == _cur else "")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(_mk('ban') + await _trans('ban_btn', lang, "🚫"),
                callback_data=f"set_warn_penalty:ban:{chat_id}"),
             InlineKeyboardButton(_mk('mute') + await _trans('mute_btn', lang, "🔇"),
                callback_data=f"set_warn_penalty:mute:{chat_id}")],
            [InlineKeyboardButton(_mk('kick') + await _trans('kick_btn', lang, "👢"),
                callback_data=f"set_warn_penalty:kick:{chat_id}"),
             InlineKeyboardButton(_mk('restrict') + await _trans('restrict_btn', lang, "🔒"),
                callback_data=f"set_warn_penalty:restrict:{chat_id}")],
            [InlineKeyboardButton(KeyboardFactory.get_text("back", lang),
                callback_data=f"sec_warn:{chat_id}")]])
        await _safe_edit(query,
            await _trans('choose_warn_penalty', lang, "⚖️"),
            reply_markup=kb, bot=context.bot)"""

# =============================================================================
# EDIT 3: set_warn_penalty handler → toast + stay
# =============================================================================
OLD_3 = """            await DB.update_security_settings(chat_id,
                warn_penalty=penalty_type)
            await SecurityCallbacks._invalidate_security_settings_cache(
                chat_id)
            await SecurityCallbacks._refresh_security_view(
                query, context, chat_id, lang)
            return True"""

NEW_3 = """            await DB.update_security_settings(chat_id,
                warn_penalty=penalty_type)
            await SecurityCallbacks._invalidate_security_settings_cache(
                chat_id)
            # 🆕 v5.7.60: toast + stay in warn penalty menu
            _penalty_toast = {
                'mute': '✅ تم تعيين الكتم', 'ban': '✅ تم تعيين الحظر',
                'kick': '✅ تم تعيين الطرد', 'restrict': '✅ تم تعيين التقييد',
                'none': '✅ تم إلغاء العقوبة',
            }
            try:
                await query.answer(
                    _penalty_toast.get(penalty_type, '✅'),
                    show_alert=False)
            except Exception:
                pass
            await SecurityCallbacks._show_warn_penalty_types(
                update, context, query, chat_id, lang,
                current_penalty=penalty_type)
            return True"""

# =============================================================================
# EDIT 4: sec_set_del_penalty handler → toast + stay
# =============================================================================
OLD_4 = """            if penalty_type in valid_types:
                await DB.update_security_settings(chat_id,
                    delete_penalty=penalty_type)
            else:
                await _safe_edit(query,
                    await _trans('invalid_penalty_type', lang, "❌"),
                    bot=context.bot)
                return True
            await SecurityCallbacks._invalidate_security_settings_cache(
                chat_id)
            await SecurityCallbacks._refresh_security_view(
                query, context, chat_id, lang)
            return True"""

NEW_4 = """            if penalty_type in valid_types:
                await DB.update_security_settings(chat_id,
                    delete_penalty=penalty_type)
            else:
                await _safe_edit(query,
                    await _trans('invalid_penalty_type', lang, "❌"),
                    bot=context.bot)
                return True
            await SecurityCallbacks._invalidate_security_settings_cache(
                chat_id)
            # 🆕 v5.7.60: toast + stay in del penalty menu
            _penalty_toast = {
                'mute': '✅ تم تعيين الكتم', 'ban': '✅ تم تعيين الحظر',
                'kick': '✅ تم تعيين الطرد', 'restrict': '✅ تم تعيين التقييد',
                'none': '✅ تم إلغاء العقوبة',
            }
            try:
                await query.answer(
                    _penalty_toast.get(penalty_type, '✅'),
                    show_alert=False)
            except Exception:
                pass
            await SecurityCallbacks._show_penalty_durations(
                update, context, query, chat_id, lang,
                penalty_type='delete_penalty')
            return True"""

# =============================================================================
# EDIT 5: sec_set_antiflood_penalty handler → toast + stay
# =============================================================================
OLD_5 = """            if penalty_type in _get_valid_penalty_types():
                await DB.update_security_settings(chat_id,
                    antiflood_penalty=penalty_type)
                await SecurityCallbacks._invalidate_security_settings_cache(
                    chat_id
                )
                await SecurityCallbacks._refresh_security_view(
                    query, context, chat_id, lang)
            return True"""

NEW_5 = """            if penalty_type in _get_valid_penalty_types():
                await DB.update_security_settings(chat_id,
                    antiflood_penalty=penalty_type)
                await SecurityCallbacks._invalidate_security_settings_cache(
                    chat_id
                )
                # 🆕 v5.7.60: toast + stay in antiflood penalty menu
                _penalty_toast = {
                    'mute': '✅ تم تعيين الكتم', 'ban': '✅ تم تعيين الحظر',
                    'kick': '✅ تم تعيين الطرد', 'restrict': '✅ تم تعيين التقييد',
                    'none': '✅ تم إلغاء العقوبة',
                }
                try:
                    await query.answer(
                        _penalty_toast.get(penalty_type, '✅'),
                        show_alert=False)
                except Exception:
                    pass
                await SecurityCallbacks._show_penalty_type_selection(
                    update, context, query, chat_id, lang,
                    'antiflood_penalty',
                    current_penalty=penalty_type)
            return True"""

# =============================================================================
# EDIT 6: sec_set_night_action handler → toast + stay
# =============================================================================
OLD_6 = """            if action_type in _get_valid_penalty_types():
                await DB.update_security_settings(chat_id,
                    night_mode_action=action_type)
                await SecurityCallbacks._invalidate_security_settings_cache(
                    chat_id
                )
                await SecurityCallbacks._refresh_security_view(
                    query, context, chat_id, lang)
            else:
                await _safe_edit(query,
                    await _trans('invalid_penalty_type', lang, "❌"),
                    bot=context.bot)
            return True"""

NEW_6 = """            if action_type in _get_valid_penalty_types():
                await DB.update_security_settings(chat_id,
                    night_mode_action=action_type)
                await SecurityCallbacks._invalidate_security_settings_cache(
                    chat_id
                )
                # 🆕 v5.7.60: toast + stay in night action menu
                _penalty_toast = {
                    'mute': '✅ تم تعيين الكتم', 'ban': '✅ تم تعيين الحظر',
                    'kick': '✅ تم تعيين الطرد', 'restrict': '✅ تم تعيين التقييد',
                    'none': '✅ تم إلغاء العقوبة',
                }
                try:
                    await query.answer(
                        _penalty_toast.get(action_type, '✅'),
                        show_alert=False)
                except Exception:
                    pass
                await SecurityCallbacks._show_penalty_type_selection(
                    update, context, query, chat_id, lang,
                    'night_action',
                    current_penalty=action_type)
            else:
                await _safe_edit(query,
                    await _trans('invalid_penalty_type', lang, "❌"),
                    bot=context.bot)
            return True"""

EDITS = [
    ("penalty_type_selection + marker", OLD_1, NEW_1),
    ("warn_penalty_types + marker", OLD_2, NEW_2),
    ("set_warn_penalty handler toast+stay", OLD_3, NEW_3),
    ("sec_set_del_penalty handler toast+stay", OLD_4, NEW_4),
    ("sec_set_antiflood_penalty handler toast+stay", OLD_5, NEW_5),
    ("sec_set_night_action handler toast+stay", OLD_6, NEW_6),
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
            print(f"  ✅ Applied: {label}")
        elif new_str[:60] in content:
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

    try:
        ast.parse(content, filename=str(FILE))
    except SyntaxError as e:
        print(f"❌ Final syntax error: {e}")
        return 1

    content += f"\n# {FLAG}\n"
    FILE.write_text(content, encoding="utf-8")

    print(f"✅ Applied {FLAG}")
    print(f"   Edits: {applied}, skipped: {skipped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
