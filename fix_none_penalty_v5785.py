#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_none_penalty_v5785.py -- v5.7.85

FIX: auto_penalty='none' في DB → العقوبة لا تُطبَّق

المشكلة:
  _resolve_penalty() يستدعي settings.get('auto_penalty', 'mute')
  لكن لو DB لديها auto_penalty='none' (القيمة الافتراضية القديمة)،
  يُرجِع 'none' وليس 'mute'. ثم:
    if ptype == 'none': return None, 0  ← لا عقوبة!

الحل:
  في الفرع else (الذي يعالج banned_word وغيرها)،
  لو ptype == 'none'، غيّره إلى 'mute'.
"""
import ast
import sys
from pathlib import Path

FILE = Path("handlers/handlers_message.py")
FLAG = "FIX-NONE-PENALTY-V5785"

OLD = """        else:
            ptype = settings.get('auto_penalty', 'mute')
        if ptype == 'none' or ptype is None:
            return None, 0"""

NEW = """        else:
            ptype = settings.get('auto_penalty', 'mute')
            if ptype == 'none':
                ptype = 'mute'
        if ptype == 'none' or ptype is None:
            return None, 0"""


def main():
    if not FILE.exists():
        print(f"❌ {FILE} missing"); return 1
    content = FILE.read_text(encoding="utf-8")
    if FLAG in content:
        print(f"✅ SKIP: already applied"); return 0
    if OLD not in content:
        print("⚠️ Pattern not found"); return 1
    new_content = content.replace(OLD, NEW, 1)
    try:
        ast.parse(new_content, filename=str(FILE))
    except SyntaxError as e:
        print(f"❌ Syntax error: {e}"); return 1
    new_content += f"\n# {FLAG}\n"
    FILE.write_text(new_content, encoding="utf-8")
    print(f"✅ Applied {FLAG}")
    print(f"   auto_penalty='none' → 'mute' for generic violations")
    return 0

if __name__ == "__main__": sys.exit(main())
