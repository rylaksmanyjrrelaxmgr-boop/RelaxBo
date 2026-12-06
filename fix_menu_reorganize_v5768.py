#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_menu_reorganize_v5768.py -- v5.7.68

FIX-MENU-REORGANIZE-V5768: إعادة تنظيم قوائم الأمان والأدمن

المشكلة:
  security: 25 صف، 48 زر — مبعثرة وغير منظّمة
  admin_panel: 38 صف، 57 زر — ضخمة وصعبة التنقّل

الحل:
  إعادة ترتيب الأزرار في مجموعات منطقية.
  كل الأزرار محفوظة — لا حذف. فقط التخطيط يتغيّر.

🆕 FIX: sec_voice مُضاف للقائمة (كان مفقوداً → تخطّى security)

Safe:
  - لا يحذف أي زر
  - لا يغيّر callback_data
  - يتحقق من JSON validity
  - idempotent
"""

import json
import sys
from pathlib import Path

FILE = Path("buttons_config_ar.json")
FLAG = "FIX-MENU-REORGANIZE-V5768"

# قائمة الأمان المُعادة التنظيم (49 زر مع sec_voice، ترتيب أفضل)
SECURITY_ROWS = [
    ["sec_links", "sec_mentions", "sec_forward"],
    ["sec_video", "sec_audio", "sec_voice", "sec_anim"],
    ["sec_doc", "sec_sticker", "sec_service"],
    ["sec_poll", "sec_game", "sec_videonote"],
    ["sec_at_channel", "sec_tg_scheme", "sec_button_links"],
    ["sec_emails", "sec_protected_any", "sec_postbot"],
    ["sec_flood", "sec_slow", "sec_night"],
    ["sec_slow_mode_seconds"],
    ["sec_banned_words", "sec_nsfw", "sec_maxlen"],
    ["sec_welcome", "sec_goodbye"],
    ["sec_welcome_text", "sec_goodbye_text"],
    ["sec_approve_join", "sec_reject_join"],
    ["sec_warn", "sec_warn_count"],
    ["sec_warn_penalty", "sec_warn_penalty_duration"],
    ["sec_violation_penalties"],
    ["sec_penalty", "sec_del_pen", "sec_penalty_durations"],
    ["sec_adv_act", "sec_act_log"],
    ["sec_auto_reply_menu"],
    ["log_channel_btn"],
    ["sec_antiflood_settings", "sec_night_settings"],
    ["sec_enable_all", "sec_disable_all", "sec_close"],
]

# لوحة الأدمن المُعادة التنظيم (57 زر، نفس الأزرار، ترتيب أفضل)
ADMIN_PANEL_ROWS = [
    ["admin_analytics"],
    ["admin_metrics_live"],
    ["mb_panel"],
    ["admin_users", "admin_banned"],
    ["admin_unban_all"],
    ["admin_ban_user", "admin_unban_user"],
    ["admin_channels", "admin_banned_ch"],
    ["admin_activate_ch"],
    ["admin_groups", "admin_banned_gr"],
    ["admin_unban_gr"],
    ["admin_add_admin", "admin_rem_admin", "admin_list_admins"],
    ["admin_ram", "admin_stats", "admin_uptime"],
    ["admin_metrics"],
    ["admin_backup", "admin_restore"],
    ["admin_upload_backup", "admin_show_backups"],
    ["admin_update_ch_btn"],
    ["admin_send_update", "admin_set_update_ch", "admin_show_update"],
    ["admin_force_sub", "admin_set_force", "admin_disable_force"],
    ["admin_broadcast"],
    ["admin_tickets", "admin_del_tickets"],
    ["admin_log_ch", "admin_set_log_ch"],
    ["admin_replies"],
    ["admin_add_reply", "admin_list_replies", "admin_del_reply"],
    ["admin_banned_words", "admin_add_banned"],
    ["admin_list_banned", "admin_rem_banned"],
    ["admin_create_contest", "admin_declare_winner"],
    ["admin_declare_winner_sel", "admin_del_contest"],
    ["admin_export_replies", "admin_import_replies", "admin_import_github"],
    ["admin_refresh_cache"],
    ["admin_invoices", "admin_payment_logs"],
    ["admin_grant_free"],
    ["back"],
]


def verify_all_buttons(old_rows, new_rows):
    """تأكّد أن كل الأزرار في القديم موجودة في الجديد."""
    old_btns = set()
    for row in old_rows:
        for btn in row:
            old_btns.add(btn)
    new_btns = set()
    for row in new_rows:
        for btn in row:
            new_btns.add(btn)
    missing = old_btns - new_btns
    extra = new_btns - old_btns
    return missing, extra


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود")
        return 1

    content = FILE.read_text(encoding="utf-8")

    if FLAG in content:
        print(f"✅ SKIP: {FLAG} already applied")
        return 0

    data = json.loads(content)
    menus = data.get("menus", {})

    changes = 0

    # 1. Reorganize security menu
    if "security" in menus:
        old_rows = menus["security"].get("rows", [])
        missing, extra = verify_all_buttons(old_rows, SECURITY_ROWS)
        if missing:
            print(f"⚠️ security: {len(missing)} buttons would be LOST: {missing}")
        elif extra:
            print(f"⚠️ security: {len(extra)} NEW buttons (unexpected): {extra}")
        else:
            old_count = len(old_rows)
            new_count = len(SECURITY_ROWS)
            menus["security"]["rows"] = SECURITY_ROWS
            changes += 1
            print(f"  ✅ security: {old_count} rows → {new_count} rows (all buttons preserved)")

    # 2. Reorganize admin_panel menu
    if "admin_panel" in menus:
        old_rows = menus["admin_panel"].get("rows", [])
        missing, extra = verify_all_buttons(old_rows, ADMIN_PANEL_ROWS)
        if missing:
            print(f"⚠️ admin_panel: {len(missing)} buttons would be LOST: {missing}")
        elif extra:
            print(f"⚠️ admin_panel: {len(extra)} NEW buttons (unexpected): {extra}")
        else:
            old_count = len(old_rows)
            new_count = len(ADMIN_PANEL_ROWS)
            menus["admin_panel"]["rows"] = ADMIN_PANEL_ROWS
            changes += 1
            print(f"  ✅ admin_panel: {old_count} rows → {new_count} rows (57 buttons preserved)")

    if changes == 0:
        print("❌ No changes applied")
        return 1

    # Write back
    FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n✅ Applied {FLAG}")
    print(f"   Changes: {changes} menus reorganized")
    print(f"   Zero buttons removed, zero callback_data changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
