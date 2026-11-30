#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_cpu_balance_v5747.py -- v5.7.47

FIX-CPU-BALANCE-V5747: إعادة توازن CPU vs دقة الكشف

المشكلة:
  بعد v5.7.46، اختفت التحذيرات من المجموعات لأن:
  - Pool workers خُفِّض من 16 إلى 4 (قدرة متوازية 48 → 8، انخفاض 83%)
  - CPU throttle ينتظر 200ms عند CPU ≥ 80% (تأخير كل مهمة كشف)
  - OCR pass الثاني تُخطِّي للصور الفارغة (فوات نص في بعض الصور)
  - upscale للصور الصغيرة قُلِّص من 4x إلى 2x (OCR أقل دقة)

  النتيجة: طابور الكشف يمتلئ → رسائل تتجاوز timeout → كشف يُتخطّى →
  تحذيرات (spam, NSFW, banned words) لا تُرسل.

الحل (5 تعديلات في handlers/handlers_message_detectors.py):
  1. Pool workers clamp: 4 → 8 (قدرة متوازية 8 → 24)
  2. Async concurrency clamp: 2 → 3 (50% أكثر)
  3. Throttle threshold: 80 → 95 (أقل عدوانية)
  4. Throttle delay: 0.2 → 0.05 (75% أقصر)
  5. استعادة OCR pass الثاني (revert FIX-CPU-1)

التشغيل: AFTER fix_cpu_v5746.py + fix_cpu_clamp_v5746.py في Dockerfile.

Idempotent: يكتشف FLAG فيتخطّى.
Safe: AST parse بعد كل تعديل. لا يُلمس أي ملف آخر.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers/handlers_message_detectors.py")
FLAG = "FIX-CPU-BALANCE-V5747"

# =============================================================================
# EDIT 1: Pool workers clamp 4 → 8
# =============================================================================
OLD_1 = """_POOL_MAX_WORKERS = min(_env_int("DETECTOR_POOL_WORKERS", 4), 4)"""

NEW_1 = """_POOL_MAX_WORKERS = min(_env_int("DETECTOR_POOL_WORKERS", 8), 8)"""

# =============================================================================
# EDIT 2: Async concurrency clamp 2 → 3
# =============================================================================
OLD_2 = """DETECTOR_ASYNC_CONCURRENCY = min(
    max(1, _env_int("DETECTOR_ASYNC_CONCURRENCY", 2)),
    2,
)"""

NEW_2 = """DETECTOR_ASYNC_CONCURRENCY = min(
    max(1, _env_int("DETECTOR_ASYNC_CONCURRENCY", 3)),
    3,
)"""

# =============================================================================
# EDIT 3: Throttle threshold 80 → 95 (max() ensures >= 95 even if env says lower)
# =============================================================================
OLD_3 = """_CPU_THROTTLE_THRESHOLD = _env_float("DETECTOR_CPU_THROTTLE_THRESHOLD", 80.0)"""

NEW_3 = """_CPU_THROTTLE_THRESHOLD = max(_env_float("DETECTOR_CPU_THROTTLE_THRESHOLD", 95.0), 95.0)"""

# =============================================================================
# EDIT 4: Throttle delay 0.2 → 0.05 (min() ensures <= 0.05 even if env says higher)
# =============================================================================
OLD_4 = """_CPU_THROTTLE_DELAY = _env_float("DETECTOR_CPU_THROTTLE_DELAY", 0.2)"""

NEW_4 = """_CPU_THROTTLE_DELAY = min(_env_float("DETECTOR_CPU_THROTTLE_DELAY", 0.05), 0.05)"""

# =============================================================================
# EDIT 5: Revert FIX-CPU-1 — restore OCR second pass for ALL < 5 chars
# (was: only if 1 <= len < 5, skipping blank images)
# =============================================================================
OLD_5 = """        # 🆕 v5.7.46 FIX-CPU-1: skip the second `--psm 11` pass when the
        # first pass returned nothing. Previously, any image with <5 chars
        # (including totally blank images — the most common case) triggered
        # a second full OCR pass, doubling CPU on exactly the cheapest
        # inputs. Keep the second pass only when there IS some text but
        # not enough (<5 chars) — that's the original use case.
        cur_len = len(text.strip())
        if 1 <= cur_len < 5:
            text2 = pytesseract.image_to_string(
                image, lang=languages, config="--psm 11"
            )
            if len(text2.strip()) > cur_len:
                text = text2
        return text.strip()"""

NEW_5 = """        # 🆕 v5.7.47 FIX-CPU-BALANCE: restored second `--psm 11` pass for
        # ALL images with <5 chars (revert of v5.7.46 FIX-CPU-1).
        # FIX-CPU-1 skipped blank images to save CPU, but this caused
        # some text-bearing images to go undetected → warnings missing.
        # Now: if first pass returns < 5 chars, try second pass (original
        # behavior). CPU cost is offset by FIX-CPU-2 (LUT) + FIX-CPU-3.
        if len(text.strip()) < 5:
            text2 = pytesseract.image_to_string(
                image, lang=languages, config="--psm 11"
            )
            if len(text2.strip()) > len(text.strip()):
                text = text2
        return text.strip()"""

EDITS = [
    ("pool workers 4→8", OLD_1, NEW_1),
    ("async concurrency 2→3", OLD_2, NEW_2),
    ("throttle threshold 80→95", OLD_3, NEW_3),
    ("throttle delay 0.2→0.05", OLD_4, NEW_4),
    ("restore OCR 2nd pass", OLD_5, NEW_5),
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

    # Add FLAG comment at the end of the file for idempotency
    content += f"\n# {FLAG}\n"

    # Write back
    FILE.write_text(content, encoding="utf-8")

    print(f"✅ Applied {FLAG}")
    print(f"   File: {FILE}")
    print(f"   Edits applied: {applied}, already-applied: {skipped}")
    print(f"   Verified: AST parse OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
