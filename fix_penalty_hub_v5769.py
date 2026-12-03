#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_penalty_hub_v5769.py -- v5.7.69
FIX-PENALTY-HUB-V5769: قائمة عقوبات موحّدة — زر واحد بدل 8 مبعثرة
"""
import ast, json, sys
from pathlib import Path

SEC_FILE = Path("handlers/callback_security.py")
BTN_FILE = Path("buttons_config_ar.json")
FLAG = "FIX-PENALTY-HUB-V5769"

FUNC_MARKER = "    @staticmethod\n    async def _show_all_penalty_durations_menu(query, context, chat_id, lang):"

HANDLER_OLD = '        # ─── sec_penalty_durations:<chat> ─────────────────────────\n        if data.startswith("sec_penalty_durations:"):'
HANDLER_NEW = """        # ─── sec_penalty_hub:<chat> ──────────────────────────────
        # 🆕 v5.7.69: قائمة عقوبات موحّدة
        if data.startswith("sec_penalty_hub:"):
            await SecurityCallbacks._show_penalty_hub(
                query, context, chat_id, lang)
            return

        # ─── sec_penalty_durations:<chat> ─────────────────────────
        if data.startswith("sec_penalty_durations:"):"""

HUB_FUNC = '''    @staticmethod
    async def _show_penalty_hub(query, context, chat_id, lang):
        """🆕 v5.7.69: عرض كل العقوبات في قائمة واحدة موحّدة."""
        try:
            settings = await SecurityCallbacks._get_security_settings_cached(
                chat_id) or {}
            _PL = {'mute': '🔇 كتم', 'ban': '🚫 حظر', 'kick': '👢 طرد',
                    'restrict': '🔒 تقييد', 'warn': '⚠️ تحذير',
                    'none': '✅ لا عقوبة'}
            def _fd(secs):
                if not secs or secs == 0: return 'دائم'
                if secs >= 86400: return f'{secs // 86400}ي'
                if secs >= 3600: return f'{secs // 3600}س'
                if secs >= 60: return f'{secs // 60}د'
                return f'{secs}ث'
            kb = []
            ap = settings.get('auto_penalty', 'none')
            ad = int(settings.get('auto_mute_duration', 3600) or 3600)
            kb.append([InlineKeyboardButton(
                f"🔗 الروابط والمنشنات: {_PL.get(ap, ap)} ({_fd(ad)})",
                callback_data=f"sec_penalty:{chat_id}")])
            wp = settings.get('warn_penalty', 'mute')
            wd = int(settings.get('warn_penalty_duration', 3600) or 3600)
            kb.append([InlineKeyboardButton(
                f"⚠️ التحذيرات: {_PL.get(wp, wp)} ({_fd(wd)})",
                callback_data=f"sec_warn_penalty:{chat_id}")])
            dp = settings.get('delete_penalty', 'none')
            kb.append([InlineKeyboardButton(
                f"🗑️ الحذف: {_PL.get(dp, dp)}",
                callback_data=f"sec_del_pen:{chat_id}")])
            fp = settings.get('antiflood_penalty', 'mute')
            kb.append([InlineKeyboardButton(
                f"🌊 الفيضان: {_PL.get(fp, fp)}",
                callback_data=f"sec_antiflood_settings:{chat_id}")])
            np_ = settings.get('night_mode_action', 'mute')
            kb.append([InlineKeyboardButton(
                f"🌙 الوضع الليلي: {_PL.get(np_, np_)}",
                callback_data=f"sec_night_settings:{chat_id}")])
            kb.append([
                InlineKeyboardButton("⏱️ مدد العقوبات", callback_data=f"sec_penalty_durations:{chat_id}"),
                InlineKeyboardButton("🚨 مخالفات", callback_data=f"sec_violation_settings:{chat_id}")
            ])
            kb.append([InlineKeyboardButton(
                KeyboardFactory.get_text("back", lang),
                callback_data=f"sec_close:{chat_id}")])
            await _safe_edit(query, "⚖️ العقوبات",
                reply_markup=InlineKeyboardMarkup(kb), bot=context.bot)
        except Exception as e:
            logger.error(f"_show_penalty_hub: {e}", exc_info=True)

'''

def fix_python():
    if not SEC_FILE.exists(): return False
    content = SEC_FILE.read_text(encoding="utf-8")
    if FLAG in content:
        print(f"  ⏭️  {SEC_FILE.name}: already applied"); return True
    if HANDLER_OLD in content:
        content = content.replace(HANDLER_OLD, HANDLER_NEW, 1)
        print(f"  ✅ {SEC_FILE.name}: handler added")
    elif "sec_penalty_hub:" in content:
        print(f"  ⏭️  {SEC_FILE.name}: handler exists")
    else:
        print(f"  ⚠️ handler marker not found"); return False
    if FUNC_MARKER in content and "async def _show_penalty_hub" not in content:
        content = content.replace(FUNC_MARKER, HUB_FUNC + FUNC_MARKER, 1)
        print(f"  ✅ {SEC_FILE.name}: function added")
    elif "async def _show_penalty_hub" in content:
        print(f"  ⏭️  {SEC_FILE.name}: function exists")
    else:
        print(f"  ⚠️ function marker not found"); return False
    try: ast.parse(content, filename=str(SEC_FILE))
    except SyntaxError as e: print(f"  ❌ {e}"); return False
    content += f"\n# {FLAG}\n"
    SEC_FILE.write_text(content, encoding="utf-8")
    return True

def fix_json():
    if not BTN_FILE.exists(): return False
    content = BTN_FILE.read_text(encoding="utf-8")
    if "sec_penalty_hub" in content:
        print(f"  ⏭️  {BTN_FILE.name}: has sec_penalty_hub"); return True
    data = json.loads(content)
    if "texts" not in data: data["texts"] = {}
    data["texts"]["sec_penalty_hub"] = "⚖️ العقوبات"
    menus = data.get("menus", {})
    if "security" not in menus: return False
    rows = menus["security"].get("rows", [])
    penalty_btns = {"sec_warn", "sec_warn_count", "sec_warn_penalty",
        "sec_warn_penalty_duration", "sec_violation_penalties",
        "sec_penalty", "sec_del_pen", "sec_penalty_durations"}
    new_rows = []; found = False
    for row in rows:
        if any(btn in penalty_btns for btn in row):
            if not found: new_rows.append(["sec_penalty_hub"]); found = True
        else: new_rows.append(row)
    if not found: return False
    menus["security"]["rows"] = new_rows
    BTN_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  ✅ {BTN_FILE.name}: {len(rows)}→{len(new_rows)} rows"); return True

def main():
    print(f"=== {FLAG} ===\n")
    py = fix_python(); print()
    js = fix_json()
    if py and js: print(f"\n✅ Applied {FLAG}"); return 0
    print(f"\n❌ Failed"); return 1

if __name__ == "__main__": sys.exit(main())
