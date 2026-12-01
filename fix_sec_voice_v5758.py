#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_sec_voice_v5758.py -- v5.7.58

FIX-SEC-VOICE-V5758: إضافة زر sec_voice لقائمة security في كل
ملفات buttons_config_*.json (17 لغة).

المشكلة:
  زر "حذف الرسائل الصوتية" (sec_voice) موجود في:
    - SECURITY_TOGGLE_MAP ("voice": "delete_voice") ✅
    - buttons_config_*.json texts ✅ (label موجود)
    - utils.py KeyboardFactory fallback ✅
  لكنه غير موجود في menus.security.rows في أي ملف JSON.
  لأن KeyboardFactory.get_menu() يقرأ من JSON أولاً، الزر لا يظهر.

الحل:
  إدراج صف جديد ["sec_voice"] بعد الصف الذي يحتوي على sec_audio
  في كل ملف buttons_config_*.json.

Idempotent: يتخطى الملفات التي تحتوي بالفعل على sec_voice.
Safe: JSON parse + write بكامل الملف.
"""

import json
import sys
from pathlib import Path

FLAG = "FIX-SEC-VOICE-V5758"

# All buttons_config_*.json files
FILES = sorted(Path(".").glob("buttons_config_*.json"))


def fix_file(filepath: Path) -> str:
    """Fix a single buttons_config file. Returns status string."""
    try:
        content = filepath.read_text(encoding="utf-8")
        data = json.loads(content)
    except Exception as e:
        return f"❌ {filepath.name}: JSON parse error: {e}"

    # Get security menu rows
    menus = data.get("menus", {})
    sec_menu = menus.get("security", {})
    rows = sec_menu.get("rows", [])

    if not rows:
        return f"⚠️ {filepath.name}: no security menu found"

    # Check if sec_voice already exists
    all_buttons = [btn for row in rows for btn in row]
    if "sec_voice" in all_buttons:
        return f"⏭️ {filepath.name}: sec_voice already present"

    # Check if sec_voice label exists in texts
    texts = data.get("texts", {})
    if "sec_voice" not in texts:
        return f"⚠️ {filepath.name}: sec_voice label missing in texts"

    # Find the row containing sec_audio
    audio_row_idx = None
    for i, row in enumerate(rows):
        if "sec_audio" in row:
            audio_row_idx = i
            break

    if audio_row_idx is None:
        # Fallback: find row with sec_video
        for i, row in enumerate(rows):
            if "sec_video" in row:
                audio_row_idx = i
                break

    if audio_row_idx is None:
        # Last resort: insert before the last row (usually sec_close)
        insert_idx = len(rows) - 1 if rows else 0
    else:
        insert_idx = audio_row_idx + 1

    # Insert ["sec_voice"] as a new row
    rows.insert(insert_idx, ["sec_voice"])

    # Update the data structure
    sec_menu["rows"] = rows
    menus["security"] = sec_menu
    data["menus"] = menus

    # Write back with proper formatting
    try:
        filepath.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )
        return f"✅ {filepath.name}: added sec_voice (row {insert_idx + 1})"
    except Exception as e:
        return f"❌ {filepath.name}: write error: {e}"


def main() -> int:
    if not FILES:
        print("❌ No buttons_config_*.json files found")
        return 1

    print(f"=== {FLAG} — fixing {len(FILES)} files ===\n")

    fixed = 0
    skipped = 0
    errors = 0

    for f in FILES:
        result = fix_file(f)
        print(f"  {result}")
        if result.startswith("✅"):
            fixed += 1
        elif result.startswith("⏭️"):
            skipped += 1
        else:
            errors += 1

    print(f"\n=== Summary: ✅ {fixed} fixed, ⏭️ {skipped} skipped, ❌ {errors} errors ===")
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
