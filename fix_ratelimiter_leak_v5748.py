#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_ratelimiter_leak_v5748.py -- v5.7.48

FIX-RATELIMITER-LEAK-V5748: إصلاح تسريب semaphore في safe_send

المشكلة الحرجة:
  safe_send() يستدعي RATE_LIMITER.acquire() لكن لا يستدعي release() أبداً.
  هناك 16 return statement في الدالة، كل واحد يُسرّب slot من الـ semaphore.
  بعد 50 استدعاء (max_concurrent=50)، الـ semaphore ممتلئ نهائياً →
  كل استدعاء بعده ينتظر 3s ثم timeout → "⚠️ RateLimiter internal timeout"
  → المعالج يستغرق 4s بدلاً من <1s.

الحل:
  1. إعادة تسمية safe_send → _safe_send_impl (بدون acquire)
  2. إنشاء safe_send جديد (wrapper) يضمن acquire + release في finally
  3. رفع max_concurrent: 50 → 80 (هامش إضافي)
  4. جعل ProcessPoolExecutor كسولاً (lazy) لتوفير الذاكرة

Idempotent: يكتشف FLAG فيتخطّى.
Safe: AST parse بعد كل تعديل.
"""

import ast
import sys
from pathlib import Path

FLAG = "FIX-RATELIMITER-LEAK-V5748"

UTILS = Path("utils.py")

OLD_SAFE_SEND = '''async def safe_send(bot, chat_id: int, text: str, reply_markup=None,
                    parse_mode: str = "HTML",
                    **kwargs):
    if not text and not any(
        k in kwargs for k in ['photo', 'video', 'document', 'audio',
                              'voice', 'animation', 'sticker', 'video_note']
    ):
        return None
    try:
        await asyncio.wait_for(RATE_LIMITER.acquire(), timeout=3.0)
    except asyncio.TimeoutError:
        RATE_LIMITER.report_internal_timeout()
    text = TextUtils.sanitize(text, max_len=4096) if text else ""'''

NEW_SAFE_SEND = '''# 🆕 v5.7.48 FIX-RATELIMITER-LEAK: wrapper يضمن release() دائماً
async def safe_send(bot, chat_id: int, text: str, reply_markup=None,
                    parse_mode: str = "HTML",
                    **kwargs):
    """Wrapper that ensures RATE_LIMITER.release() is always called."""
    _acquired = False
    try:
        await asyncio.wait_for(RATE_LIMITER.acquire(), timeout=5.0)
        _acquired = True
    except asyncio.TimeoutError:
        RATE_LIMITER.report_internal_timeout()
    try:
        return await _safe_send_impl(
            bot, chat_id, text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            **kwargs,
        )
    finally:
        if _acquired:
            RATE_LIMITER.release()


async def _safe_send_impl(bot, chat_id: int, text: str, reply_markup=None,
                    parse_mode: str = "HTML",
                    **kwargs):
    if not text and not any(
        k in kwargs for k in ['photo', 'video', 'document', 'audio',
                              'voice', 'animation', 'sticker', 'video_note']
    ):
        return None
    text = TextUtils.sanitize(text, max_len=4096) if text else ""'''

OLD_RATE = "RATE_LIMITER = RateLimiter(max_concurrent=50, max_per_second=30)"
NEW_RATE = "RATE_LIMITER = RateLimiter(max_concurrent=80, max_per_second=30)"

ANALYTICS = Path("handlers_analytics.py")

OLD_POOL = '''try:
    _AUDIT_EXECUTOR = concurrent.futures.ProcessPoolExecutor(max_workers=2)
    _AUDIT_EXECUTOR_TYPE = "process"
except Exception as _ppe_init_err:
    logger.warning(
        "⚠️ ProcessPoolExecutor init failed, falling back to ThreadPool: %s",
        _ppe_init_err,
    )
    _AUDIT_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
        max_workers=2,
        thread_name_prefix="audit-worker",
    )
    _AUDIT_EXECUTOR_TYPE = "thread-fallback"
_AUDIT_EXECUTOR_MAX_WORKERS = 2
_AUDIT_SEMAPHORE_LIMIT = 2


def _get_audit_executor() -> concurrent.futures.Executor:
    """يعيد executor audit المخصص (معزول عن ThreadPool الافتراضي)."""
    return _AUDIT_EXECUTOR'''

NEW_POOL = '''# 🆕 v5.7.48: Lazy initialization — لا تُنشئ العمليات عند الإقلاع
# لتوفير ~100-150MB ذاكرة أثناء التشغيل العادي. تُنشأ فقط عند /audit.
_AUDIT_EXECUTOR = None
_AUDIT_EXECUTOR_TYPE = "uninitialized"


def _get_audit_executor() -> concurrent.futures.Executor:
    """يعيد executor audit المخصص. Lazy init عند أول استدعاء."""
    global _AUDIT_EXECUTOR, _AUDIT_EXECUTOR_TYPE
    if _AUDIT_EXECUTOR is None:
        try:
            _AUDIT_EXECUTOR = concurrent.futures.ProcessPoolExecutor(max_workers=2)
            _AUDIT_EXECUTOR_TYPE = "process"
            logger.info("🆕 audit ProcessPoolExecutor created (lazy, workers=2)")
        except Exception as _ppe_init_err:
            logger.warning(
                "⚠️ ProcessPoolExecutor init failed, falling back to ThreadPool: %s",
                _ppe_init_err,
            )
            _AUDIT_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
                max_workers=2,
                thread_name_prefix="audit-worker",
            )
            _AUDIT_EXECUTOR_TYPE = "thread-fallback"
    return _AUDIT_EXECUTOR'''

EDITS_UTILS = [
    ("rename safe_send + wrapper", OLD_SAFE_SEND, NEW_SAFE_SEND),
    ("RATE_LIMITER 50→80", OLD_RATE, NEW_RATE),
]


def main() -> int:
    if not UTILS.exists():
        print(f"❌ {UTILS} غير موجود")
        return 1

    content = UTILS.read_text(encoding="utf-8")

    if FLAG in content:
        print(f"✅ SKIP: {FLAG} already applied to {UTILS}")
    else:
        applied = 0
        for label, old_str, new_str in EDITS_UTILS:
            if old_str in content:
                content = content.replace(old_str, new_str, 1)
                applied += 1
                print(f"  ✅ {UTILS}: {label}")
            elif new_str in content:
                print(f"  ⏭️  {UTILS}: {label} (already applied)")
            else:
                print(f"  ⚠️ {UTILS}: {label} (pattern not found)")
            try:
                ast.parse(content, filename=str(UTILS))
            except SyntaxError as e:
                print(f"  ❌ Syntax error: {e}")
                return 1

        if applied > 0:
            content += f"\n# {FLAG}\n"
            UTILS.write_text(content, encoding="utf-8")
            print(f"✅ Applied {FLAG} to {UTILS} ({applied} edits)")

    if ANALYTICS.exists():
        a_content = ANALYTICS.read_text(encoding="utf-8")
        if "Lazy initialization" in a_content and FLAG in a_content:
            print(f"✅ SKIP: {ANALYTICS} already has lazy pool")
        elif OLD_POOL in a_content:
            a_content = a_content.replace(OLD_POOL, NEW_POOL, 1)
            try:
                ast.parse(a_content, filename=str(ANALYTICS))
            except SyntaxError as e:
                print(f"  ❌ {ANALYTICS} Syntax error: {e}")
                return 1
            if FLAG not in a_content:
                a_content += f"\n# {FLAG}\n"
            ANALYTICS.write_text(a_content, encoding="utf-8")
            print(f"  ✅ {ANALYTICS}: lazy ProcessPoolExecutor")
        else:
            print(f"  ⏭️  {ANALYTICS}: pool pattern not found (maybe already lazy)")

    print(f"\n✅ {FLAG} complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
