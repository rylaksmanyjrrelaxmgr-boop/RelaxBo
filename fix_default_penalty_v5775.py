#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_default_penalty_v5775.py -- v5.7.75

FIX-DEFAULT-PENALTY: تغيير العقوبة الافتراضية من "none" إلى "mute".
"""

import ast
import sys
from pathlib import Path

FILE = Path("utils.py")
FLAG = "FIX-DEFAULT-PENALTY-V5775"

EDITS = [
    ('"auto_penalty": "none",', '"auto_penalty": "mute",'),
    ('"warn_penalty": "ban",', '"warn_penalty": "mute",'),
    ('"delete_penalty": "none",', '"delete_penalty": "mute",'),
]


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود"); return 1
    content = FILE.read_text(encoding="utf-8")
    if FLAG in content:
        print(f"✅ SKIP: {FLAG} already applied"); return 0
    marker = "_DEFAULT_SECURITY_SETTINGS: Dict[str, Any] = {"
    block_start = content.find(marker)
    if block_start < 0:
        print("❌ _DEFAULT_SECURITY_SETTINGS not found"); return 1
    block_end = content.find("\n}", block_start)
    if block_end < 0:
        print("❌ Could not find end of _DEFAULT_SECURITY_SETTINGS"); return 1
    block = content[block_start:block_end]
    applied = 0
    for old, new in EDITS:
        if old in block:
            block = block.replace(old, new, 1)
            applied += 1
            label = old.split('"')[1]
            print(f"  ✅ {label}: {old.split('"')[3]} → {new.split('"')[3]}")
        else:
            label = old.split('"')[1]
            current = new.split('"')[3]
            print(f"  ⏭️  {label}: already {current}")
    if applied == 0:
        print("✅ All defaults already correct"); return 0
    content = content[:block_start] + block + content[block_end:]
    try:
        ast.parse(content, filename=str(FILE))
    except SyntaxError as e:
        print(f"❌ Syntax error: {e}"); return 1
    content += f"\n# {FLAG}\n"
    FILE.write_text(content, encoding="utf-8")
    print(f"\n✅ Applied {FLAG} ({applied} changes)"); return 0


if __name__ == "__main__":
    sys.exit(main())
