#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_sync_menus_v5784.py -- v5.7.84

مزامنة بنية القوائم (menus) في كل ملف buttons_config_*.json مع en.

المشكلة:
  بعض الأزرار موجودة في en menus لكن مفقودة في لغات أخرى:
  - ar: 8 buttons missing in security
  - de/es/fa/fr/hi/it/ru/tr/zh: 8 buttons missing (6 security + 2 admin)
  - ja/ko/nl/pl/pt/ur: 17 buttons missing (9 security + 5 admin + 3 other)

الحل:
  نسخ بنية menus من en إلى كل ملف (نفس الصفوف، نفس الأزرار).
  النصوص (texts) محفوظة كما هي — فقط بنية القوائم تُحدَّث.
"""
import json, sys, copy
from pathlib import Path

FLAG = "FIX-SYNC-MENUS-V5784"

def main():
    en_path = Path("buttons_config_en.json")
    if not en_path.exists():
        print("❌ en missing"); return 1
    
    en = json.loads(en_path.read_text(encoding="utf-8"))
    en_menus = en.get("menus", {})
    
    total_fixed = 0
    for f in sorted(Path(".").glob("buttons_config_*.json")):
        lang = f.stem.replace("buttons_config_", "")
        if lang == "en": continue
        
        data = json.loads(f.read_text(encoding="utf-8"))
        lang_menus = data.get("menus", {})
        
        changed = False
        for menu_name, en_menu_data in en_menus.items():
            en_btns = set()
            for row in en_menu_data.get("rows", []):
                for btn in row:
                    en_btns.add(btn)
            
            lang_btns = set()
            if menu_name in lang_menus:
                for row in lang_menus[menu_name].get("rows", []):
                    for btn in row:
                        lang_btns.add(btn)
            
            missing = en_btns - lang_btns
            if missing:
                data["menus"][menu_name] = copy.deepcopy(en_menu_data)
                changed = True
                print(f"  ✅ {lang}/{menu_name}: synced {len(missing)} buttons")
        
        if changed:
            f.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            total_fixed += 1
    
    print(f"\n✅ Fixed {total_fixed} files")
    return 0

if __name__ == "__main__": sys.exit(main())
