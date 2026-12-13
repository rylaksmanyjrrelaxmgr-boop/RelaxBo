#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
handlers/safe_edit_fix.py - إصلاح الأزرار الصامتة على الرسائل القديمة (v1.0.0)
======================================================================

المشكلة
--------
تيليجرام يمنع تعديل الرسائل الأقدم من 48 ساعة، فيرفض edit_message_text
بأخطاء مثل: "message to edit not found" / "query is too old" /
"message can't be edited".

الدالة safe_edit في handlers_callback.py كانت تعيد False في هذه الحالة
بدون إرسال أي بديل، فيبدو الزر "صامتاً": الضغطة تصل للبوت (المؤشر يتوقف
لأن callback query يُجاب مبكراً) لكن لا يظهر أي رد للمستخدم.

أشهر مثال: زر "تجربة مجانية" في القائمة الرئيسية المحفوظة من أسابيع
بعد انتهاء التجربة (30 يوماً) — الرسالة أقدم من 48 ساعة حتماً.

الحل
----
تغليف safe_edit بغلاف يضيف خطوة أخيرة: إذا فشل التعديل (أعاد False)
يُرسل النص كرسالة جديدة للمستخدم بدلاً من الصمت.

السلوك المحفوظ كما هو:
  - "message is not modified" تُعامل كنجاح (لا رسالة مكررة).
  - "message is too long" ما زالة تحذف وترسل داخل الدالة الأصلية.
  - نجاح التعديل المباشر لا يتأثر إطلاقاً (لا رسائل مكررة).

التثبيت
-------
يُنفَّذ من handlers/__init__.py بعد استيراد handlers_callback بالكامل:

    from . import safe_edit_fix
    from . import handlers_callback
    from . import callback_security
    safe_edit_fix.install(handlers_callback, callback_security)

التغطية:
  - كل استدعاءات safe_edit داخل handlers_callback.py
    (الدالة تُقرأ من module global وقت الاستدعاء)
  - كل استدعاءات callback_security عبر set_safe_edit (إعادة حقن)
"""

import logging

logger = logging.getLogger(__name__)


async def _fallback_send(query, text, reply_markup=None,
                         parse_mode="HTML", bot=None) -> bool:
    """إرسال الرد كرسالة جديدة عندما يكون تعديل الرسالة الأصلية مستحيلاً."""
    cid = None
    msg = getattr(query, "message", None)
    if msg is not None:
        cid = getattr(msg, "chat_id", None)
        if cid is None:
            # InaccessibleMessage لا يملك chat_id لكنه يملك chat.id
            cid = getattr(getattr(msg, "chat", None), "id", None)
    if cid is None and query is not None and getattr(query, "from_user", None):
        cid = query.from_user.id
    if cid is None:
        return False
    sender = bot
    if sender is None:
        try:
            sender = query.get_bot()
        except Exception:
            sender = None
    if sender is None:
        return False
    # محاولة بإرسال parse_mode المطلوب ثم محاولة نص عادي (لأخطاء HTML)
    for pm in (parse_mode, None):
        try:
            await sender.send_message(
                chat_id=cid, text=text or "...",
                reply_markup=reply_markup, parse_mode=pm)
            return True
        except Exception:
            continue
    return False


def install(handlers_callback_mod, callback_security_mod=None):
    """
    تغليف safe_edit داخل handlers_callback بحيث:
    أي فشل في التعديل يتحول إلى إرسال رسالة جديدة (لا صمت).

    يعيد الدالة المغلفة (مفيد للاختبار والتوثيق).
    """
    if getattr(handlers_callback_mod, "_safe_edit_fix_applied", False):
        return handlers_callback_mod.safe_edit

    orig = handlers_callback_mod.safe_edit

    async def safe_edit_fixed(query, text, reply_markup=None,
                              parse_mode="HTML", bot=None,
                              clear_markup=False):
        try:
            ok = await orig(query, text, reply_markup=reply_markup,
                            parse_mode=parse_mode, bot=bot,
                            clear_markup=clear_markup)
        except Exception:
            ok = False
        if ok:
            return True
        # فشل التعديل -> إرسال رسالة جديدة بدلاً من الفشل الصامت
        return await _fallback_send(query, text, reply_markup,
                                    parse_mode, bot)

    safe_edit_fixed.__name__ = "safe_edit_fixed"
    handlers_callback_mod.safe_edit = safe_edit_fixed
    handlers_callback_mod._safe_edit_fix_applied = True

    if callback_security_mod is not None:
        try:
            callback_security_mod.set_safe_edit(safe_edit_fixed)
        except Exception:
            pass

    logger.info(
        "safe_edit_fix installed: edit failures now fall back to a new "
        "message (silent >48h buttons fixed)")
    return safe_edit_fixed
