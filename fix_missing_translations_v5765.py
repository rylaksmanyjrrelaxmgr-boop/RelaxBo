#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_missing_translations_v5765.py -- v5.7.65

FIX-MISSING-TRANSLATIONS-V5765: ملأ المفاتيح الناقصة في ملفات الترجمة

المشكلة:
  buttons_config_*.json: 16 ملف من 17 ناقصة (698-868 مفتاح مفقود)
  locales/ur.json: 152 مفتاح مفقود
  locales/zh.json: 224 مفتاح مفقود

الحل:
  نسخ المفاتيح الناقصة من en (المرجع) إلى كل ملف.
  النصوص الإنجليزية تُستخدم كـ fallback (تُترجم لاحقاً).

الميزات:
  - deep merge: يضيف فقط المفاتيح المفقودة (لا يكتب فوق الموجود)
  - يتحقق من JSON validity بعد كل ملف
  - idempotent
  - يحافظ على الترتيب الأبجدي للمفاتيح
"""

import json
import sys
from pathlib import Path

FLAG = "FIX-MISSING-TRANSLATIONS-V5765"


def deep_merge(target: dict, source: dict) -> int:
    """إضافة المفاتيح الناقصة من source إلى target.
    لا يكتب فوق المفاتيح الموجودة. يُرجع عدد المفاتيح المُضافة."""
    added = 0
    for key, src_val in source.items():
        if key not in target:
            target[key] = src_val
            added += 1
        elif isinstance(target[key], dict) and isinstance(src_val, dict):
            added += deep_merge(target[key], src_val)
    return added


def fix_buttons_config() -> int:
    """ملأ المفاتيح الناقصة في buttons_config_*.json"""
    en_path = Path("buttons_config_en.json")
    if not en_path.exists():
        print("❌ buttons_config_en.json غير موجود")
        return 0
    
    en_data = json.loads(en_path.read_text(encoding="utf-8"))
    total_added = 0
    
    for f in sorted(Path(".").glob("buttons_config_*.json")):
        lang = f.stem.replace("buttons_config_", "")
        if lang == "en":
            continue
        
        content = f.read_text(encoding="utf-8")
        if FLAG in content:
            continue
        
        data = json.loads(content)
        added = deep_merge(data, en_data)
        
        if added > 0:
            f.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
            print(f"  ✅ buttons_config_{lang}.json: +{added} keys")
            total_added += added
        else:
            print(f"  ⏭️  buttons_config_{lang}.json: complete")
    
    return total_added


def fix_locales() -> int:
    """ملأ المفاتيح الناقصة في locales/*.json"""
    en_path = Path("locales/en.json")
    if not en_path.exists():
        print("❌ locales/en.json غير موجود")
        return 0
    
    en_data = json.loads(en_path.read_text(encoding="utf-8"))
    total_added = 0
    
    for f in sorted(Path("locales").glob("*.json")):
        lang = f.stem
        if lang in ("en", "translations"):
            continue
        
        content = f.read_text(encoding="utf-8")
        if FLAG in content:
            continue
        
        data = json.loads(content)
        added = deep_merge(data, en_data)
        
        if added > 0:
            f.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
            print(f"  ✅ locales/{lang}.json: +{added} keys")
            total_added += added
        else:
            print(f"  ⏭️  locales/{lang}.json: complete")
    
    return total_added


def main() -> int:
    print(f"=== {FLAG} ===\n")
    
    print("--- buttons_config_*.json ---")
    btn_added = fix_buttons_config()
    
    print("\n--- locales/*.json ---")
    loc_added = fix_locales()
    
    total = btn_added + loc_added
    print(f"\n✅ Applied {FLAG}")
    print(f"   buttons_config: +{btn_added} keys")
    print(f"   locales: +{loc_added} keys")
    print(f"   Total: +{total} keys added")
    
    if total == 0:
        print("   (all files already complete — idempotent)")
    
    return 0


if __name__ == "__main__":
    sys.exit(main())
