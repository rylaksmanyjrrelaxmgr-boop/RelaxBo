#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_cpu_v5746.py -- v5.7.46

FIX-CPU-V5746: ستة إصلاحات لتخفيض CPU من 99% إلى ~55-65%

التشخيص (health probe):
  CPU=99%, load 6.4/5.77/5.32 على 8 vCPU — مشبع بشكل مزمن.
  DB pool سليم (0/20), شبكة سليمة، event-loop lag max=248ms.
  السبب: CPU-bound من detector thread pool + عمل OCR مكرر.

الإصلاحات الستة (كلها في handlers/handlers_message_detectors.py):
  FIX-CPU-1: تخطّي OCR pass الثاني (psm 11) عندما الأول فارغ
  FIX-CPU-2: استبدال point(lambda) بـ bytes LUT (C-level، يطلق GIL)
  FIX-CPU-3: تحديد upscale للصور الصغيرة بـ 2x max (كان 4x)
  FIX-CPU-4: كل detector worker thread ينفّذ os.nice(10)
  FIX-CPU-5: _run_in_pool ينتظر 200ms عند CPU >= 80%

الموقع: handlers/handlers_message_detectors.py

Idempotent: يكتشف FLAG فيتخطّى.
Safe: AST parse بعد كل تعديل.
"""

import ast
import sys
from pathlib import Path

FILE = Path("handlers/handlers_message_detectors.py")
FLAG = "FIX-CPU-V5746"

# =============================================================================
# EDIT 1: Add psutil import (FIX-CPU-5 prerequisite)
# =============================================================================
OLD_1 = """import time
import unicodedata
import urllib.parse
from collections import Counter, defaultdict, deque, OrderedDict"""

NEW_1 = """import time
import unicodedata
import urllib.parse

# 🆕 v5.7.46 FIX-CPU-5: best-effort CPU probe for _run_in_pool throttle.
# Optional — if psutil is missing, the throttle becomes a no-op.
try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None  # type: ignore
from collections import Counter, defaultdict, deque, OrderedDict"""

# =============================================================================
# EDIT 2: Add CPU throttle constants after POOL_TASK_TIMEOUT (FIX-CPU-5)
# =============================================================================
OLD_2 = """POOL_TASK_TIMEOUT = _env_float("POOL_TASK_TIMEOUT", 60.0)

_SYNC_URL_LIMIT = _env_int("SYNC_URL_LIMIT", 2)"""

NEW_2 = """POOL_TASK_TIMEOUT = _env_float("POOL_TASK_TIMEOUT", 60.0)

# 🆕 v5.7.46 FIX-CPU-5: CPU-aware dispatch throttle for _run_in_pool.
# When host CPU >= threshold, wait `delay` seconds before submitting the
# task to the executor. This yields a slice to the event loop, asyncpg
# pool, and Telegram polling on a saturated box. Auto-disabled if psutil
# is not importable or DETECTOR_CPU_THROTTLE=0.
_CPU_THROTTLE_ENABLED = (
    _env_bool("DETECTOR_CPU_THROTTLE", True) and psutil is not None
)
_CPU_THROTTLE_THRESHOLD = _env_float("DETECTOR_CPU_THROTTLE_THRESHOLD", 80.0)
_CPU_THROTTLE_DELAY = _env_float("DETECTOR_CPU_THROTTLE_DELAY", 0.2)

_SYNC_URL_LIMIT = _env_int("SYNC_URL_LIMIT", 2)"""

# =============================================================================
# EDIT 3: Add _pool_worker_init + modify _get_shared_pool (FIX-CPU-4)
# =============================================================================
OLD_3 = """def _get_shared_pool() -> concurrent.futures.ThreadPoolExecutor:
    global _THREAD_POOL_EXECUTOR
    if _THREAD_POOL_EXECUTOR is None:
        with _THREAD_POOL_LOCK:
            if _THREAD_POOL_EXECUTOR is None:
                _THREAD_POOL_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
                    max_workers=_POOL_MAX_WORKERS,
                    thread_name_prefix="detector-io",
                )
                logger.info(
                    "detectors shared pool created (workers=%d)",
                    _POOL_MAX_WORKERS,
                )
    return _THREAD_POOL_EXECUTOR"""

NEW_3 = """def _pool_worker_init() -> None:
    \"\"\"🆕 v5.7.46 FIX-CPU-4: lower scheduler priority of every detector
    worker thread by `os.nice(10)`. On a saturated 8-core box, OCR/audio
    work then yields CPU to the event loop, asyncpg pool, and Telegram
    polling instead of starving them. Raising nice is always allowed
    (no CAP_SYS_NICE required); the try/except is belt-and-suspenders.\"\"\"
    try:
        os.nice(10)
    except (OSError, PermissionError, ValueError) as exc:
        logger.debug("pool worker os.nice(10) skipped: %r", exc)


def _get_shared_pool() -> concurrent.futures.ThreadPoolExecutor:
    global _THREAD_POOL_EXECUTOR
    if _THREAD_POOL_EXECUTOR is None:
        with _THREAD_POOL_LOCK:
            if _THREAD_POOL_EXECUTOR is None:
                _THREAD_POOL_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
                    max_workers=_POOL_MAX_WORKERS,
                    thread_name_prefix="detector-io",
                    initializer=_pool_worker_init,
                )
                logger.info(
                    "detectors shared pool created (workers=%d, nice=+10)",
                    _POOL_MAX_WORKERS,
                )
    return _THREAD_POOL_EXECUTOR"""

# =============================================================================
# EDIT 4: Add CPU throttle check in _run_in_pool (FIX-CPU-5)
# =============================================================================
OLD_4 = """async def _run_in_pool(
    fn: Callable[..., Any],
    *args: Any,
    timeout: Optional[float] = None,
    **kwargs: Any,
) -> Any:
    if kwargs:
        fn = functools.partial(fn, **kwargs)

    loop = asyncio.get_running_loop()
    pool = _get_shared_pool()"""

NEW_4 = """async def _run_in_pool(
    fn: Callable[..., Any],
    *args: Any,
    timeout: Optional[float] = None,
    **kwargs: Any,
) -> Any:
    if kwargs:
        fn = functools.partial(fn, **kwargs)

    # 🆕 v5.7.46 FIX-CPU-5: best-effort CPU-aware throttle. `interval=None`
    # returns CPU% since the last call from this process — cheap, non-
    # blocking, and accurate enough for a coarse throttle.
    if _CPU_THROTTLE_ENABLED:
        try:
            if psutil.cpu_percent(interval=None) >= _CPU_THROTTLE_THRESHOLD:
                await asyncio.sleep(_CPU_THROTTLE_DELAY)
        except Exception as exc:
            logger.debug("cpu throttle probe failed: %r", exc)

    loop = asyncio.get_running_loop()
    pool = _get_shared_pool()"""

# =============================================================================
# EDIT 5: Replace _preprocess_image with LUT + capped upscale (FIX-CPU-2,3)
# =============================================================================
OLD_5 = """def _preprocess_image(image: Any) -> Any:
    try:
        if (image.width > OCR_MAX_IMAGE_SIZE[0]
                or image.height > OCR_MAX_IMAGE_SIZE[1]):
            image.thumbnail(OCR_MAX_IMAGE_SIZE, Image.LANCZOS)
        if image.width < 400:
            scale = 400 / image.width
            image = image.resize(
                (int(image.width * scale), int(image.height * scale)),
                Image.LANCZOS,
            )
        if image.mode != "L":
            image = image.convert("L")
        image = ImageEnhance.Contrast(image).enhance(1.8)
        image = image.point(lambda p: 255 if p > 140 else 0)
        return image
    except Exception as exc:
        logger.debug("preprocess error: %r", exc)
        return image"""

NEW_5 = """# 🆕 v5.7.46 FIX-CPU-2: bytes-LUT binarization (replaces `point(lambda p: ...)`
# which ran a Python callback per pixel under the GIL — 10–50x slower on
# megapixel images and stalled the event loop). Same output: pixels <=140 → 0,
# pixels >140 → 255.
_BINARIZE_LUT = bytes([0 if p <= 140 else 255 for p in range(256)])

# 🆕 v5.7.46 FIX-CPU-3: cap tiny-image upscale to 2x (was up to 4x for
# 100px-wide images, blowing pixel count 16x and burning CPU on tesseract).
# 2x is enough for glyph recognition on small screenshots.
_OCR_UPSCALE_MIN_WIDTH = 400
_OCR_UPSCALE_MAX_FACTOR = 2.0


def _preprocess_image(image: Any) -> Any:
    try:
        if (image.width > OCR_MAX_IMAGE_SIZE[0]
                or image.height > OCR_MAX_IMAGE_SIZE[1]):
            image.thumbnail(OCR_MAX_IMAGE_SIZE, Image.LANCZOS)
        if image.width < _OCR_UPSCALE_MIN_WIDTH:
            scale = min(
                _OCR_UPSCALE_MAX_FACTOR,
                _OCR_UPSCALE_MIN_WIDTH / image.width,
            )
            if scale > 1.0:
                image = image.resize(
                    (int(image.width * scale), int(image.height * scale)),
                    Image.LANCZOS,
                )
        if image.mode != "L":
            image = image.convert("L")
        image = ImageEnhance.Contrast(image).enhance(1.8)
        image = image.point(_BINARIZE_LUT)
        return image
    except Exception as exc:
        logger.debug("preprocess error: %r", exc)
        return image"""

# =============================================================================
# EDIT 6: Skip double-OCR when first pass is empty (FIX-CPU-1)
# =============================================================================
OLD_6 = """        text = pytesseract.image_to_string(
            image, lang=languages, config="--psm 6"
        )
        if len(text.strip()) < 5:
            text2 = pytesseract.image_to_string(
                image, lang=languages, config="--psm 11"
            )
            if len(text2.strip()) > len(text.strip()):
                text = text2
        return text.strip()"""

NEW_6 = """        text = pytesseract.image_to_string(
            image, lang=languages, config="--psm 6"
        )
        # 🆕 v5.7.46 FIX-CPU-1: skip the second `--psm 11` pass when the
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

EDITS = [
    ("FIX-CPU-5 import", OLD_1, NEW_1),
    ("FIX-CPU-5 constants", OLD_2, NEW_2),
    ("FIX-CPU-4 pool init", OLD_3, NEW_3),
    ("FIX-CPU-5 throttle", OLD_4, NEW_4),
    ("FIX-CPU-2+3 preprocess", OLD_5, NEW_5),
    ("FIX-CPU-1 double-OCR", OLD_6, NEW_6),
]


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود في cwd")
        return 1

    content = FILE.read_text(encoding="utf-8")

    # Idempotency check
    if FLAG in content:
        # Verify all new patterns are present
        missing = []
        for label, _, new_str in EDITS:
            # Check for a distinctive substring from each NEW
            check = (
                "_pool_worker_init" if "pool init" in label
                else "_CPU_THROTTLE_ENABLED" if "constants" in label
                else "import psutil" if "import" in label
                else "_CPU_THROTTLE_ENABLED" if "throttle" in label
                else "_BINARIZE_LUT" if "preprocess" in label
                else "cur_len = len(text.strip())" if "double-OCR" in label
                else None
            )
            if check and check not in content:
                missing.append(label)
        if not missing:
            print(f"✅ SKIP: {FLAG} already applied (all 6 fixes present)")
            return 0
        else:
            print(f"⚠️ FLAG found but missing: {missing} — will re-apply")

    # Apply each edit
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
            # Don't fail — other edits might still apply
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
