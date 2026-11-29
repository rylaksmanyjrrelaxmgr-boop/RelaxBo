#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_cpu_clamp_v5746.py -- v5.7.46 hotfix

FIX-CPU-CLAMP-V5746: منع env vars القديمة على Render dashboard من
تجاوز قيم render.yaml.

المشكلة:
  render.yaml يضبط DETECTOR_POOL_WORKERS=4، لكن Render dashboard فيه
  قيمة قديمة DETECTOR_POOL_WORKERS=16 تتجاوزها. النتيجة: pool يُنشأ
  بـ 16 workers بدلاً من 4، والـ CPU يبقى 99%.

الحل:
  clamp في الكود يحدّ القيمة بـ min(env, 4) للـ pool workers و
  min(env, 2) للـ async concurrency. بغضّ النظر عن الـenv var،
  القيمة ما تتجاوز الحدّ.

التشغيل:
  يُشغَّل AFTER fix_cpu_v5746.py في Dockerfile.

Idempotent: يكتشف FLAG فيتخطّى.
Safe: AST parse بعد كل تعديل.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers/handlers_message_detectors.py")
FLAG = "FIX-CPU-CLAMP-V5746"

# =============================================================================
# EDIT 1: Clamp _POOL_MAX_WORKERS to max 4 (was default 8, env var could be 16)
# =============================================================================
OLD_1 = """# 🆕 v4.1.4 FIX-CRIT-4-C: default 8 بدلاً من 16 لتقليل الضغط على Render Free
_POOL_MAX_WORKERS = _env_int("DETECTOR_POOL_WORKERS", 8)"""

NEW_1 = """# 🆕 v4.1.4 FIX-CRIT-4-C: default 8 بدلاً من 16 لتقليل الضغط على Render Free
# 🆕 v5.7.46 FIX-CPU-CLAMP: cap at 4 regardless of env var. Render dashboard
# had a stale DETECTOR_POOL_WORKERS=16 overriding render.yaml's 4. This min()
# clamp ensures the pool never exceeds 4 workers. Remove once dashboard env
# vars are cleaned up.
_POOL_MAX_WORKERS = min(_env_int("DETECTOR_POOL_WORKERS", 4), 4)"""

# =============================================================================
# EDIT 2: Clamp DETECTOR_ASYNC_CONCURRENCY to max 2 (was default 3)
# =============================================================================
OLD_2 = """# 🆕 v4.1.4 FIX-CRIT-4-A: Global detector concurrency
DETECTOR_ASYNC_CONCURRENCY = max(
    1, _env_int("DETECTOR_ASYNC_CONCURRENCY", 3),
)"""

NEW_2 = """# 🆕 v4.1.4 FIX-CRIT-4-A: Global detector concurrency
# 🆕 v5.7.46 FIX-CPU-CLAMP: cap at 2 regardless of env var.
DETECTOR_ASYNC_CONCURRENCY = min(
    max(1, _env_int("DETECTOR_ASYNC_CONCURRENCY", 2)),
    2,
)"""

EDITS = [
    ("POOL_MAX_WORKERS clamp", OLD_1, NEW_1),
    ("ASYNC_CONCURRENCY clamp", OLD_2, NEW_2),
]


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود في cwd")
        return 1

    content = FILE.read_text(encoding="utf-8")

    # Idempotency check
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

        # Verify syntax after each edit
        try:
            ast.parse(content, filename=str(FILE))
        except SyntaxError as e:
            print(f"  ❌ Syntax error after {label}: {e}")
            return 1

    if applied == 0 and skipped == 0:
        print(f"❌ No edits applied — patterns don't match {FILE}")
        return 1

    # Final syntax check
    try:
        ast.parse(content, filename=str(FILE))
    except SyntaxError as e:
        print(f"❌ Final syntax error: {e}")
        return 1

    # Write back
    FILE.write_text(content, encoding="utf-8")

    print(f"✅ Applied {FLAG}")
    print(f"   File: {FILE}")
    print(f"   Edits applied: {applied}, already-applied: {skipped}")
    print(f"   Verified: AST parse OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
