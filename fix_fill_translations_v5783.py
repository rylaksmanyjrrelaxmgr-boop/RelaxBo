#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_fill_translations_v5783.py -- v5.7.83

ملأ المفاتيح الناقصة في buttons_config_*.json من en (المرجع).

المشكلة:
  fix_missing_translations_v5765.py حُذف بواسطة المالك (cleanup).
  16 ملف buttons_config يفتقد ~696 مفتاح نصي من en.
"""
import json, sys
from pathlib import Path

FLAG = "FIX-FILL-TRANSLATIONS-V5783"

def deep_merge(target, source):
    added = 0
    for key, val in source.items():
        if key not in target:
            target[key] = val
            added += 1
        elif isinstance(target[key], dict) and isinstance(val, dict):
            added += deep_merge(target[key], val)
    return added

def main():
    en_path = Path("buttons_config_en.json")
    if not en_path.exists():
        print("❌ buttons_config_en.json missing"); return 1
    en = json.loads(en_path.read_text(encoding="utf-8"))
    total = 0
    for f in sorted(Path(".").glob("buttons_config_*.json")):
        lang = f.stem.replace("buttons_config_", "")
        if lang == "en": continue
        data = json.loads(f.read_text(encoding="utf-8"))
        added = deep_merge(data, en)
        if added > 0:
            f.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"  ✅ {lang}: +{added} keys")
            total += added
        else:
            print(f"  ⏭️  {lang}: complete")
    print(f"\n✅ Total: +{total} keys")
    return 0

if __name__ == "__main__": sys.exit(main())
