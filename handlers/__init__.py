#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
handlers/__init__.py - حزمة معالجات البوت
==========================================
تجمع جميع معالجات الأوامر والرسائل والأزرار في مكان واحد لتسهيل الاستيراد.

🆕 v2.0.0:
  - إضافة chat_member (معالج تحديثات المشرفين)
  - إضافة handlers_channels_list (قائمة القنوات الجديدة)
"""

from .handlers_command import CommandHandlers
from .handlers_callback import CallbackHandlers
from .handlers_message import MessageHandlers

# ✅ معالج تحديثات المشرفين (module — يُستدعى بـ chat_member.register(app))
try:
    from . import chat_member
    CHAT_MEMBER_AVAILABLE = True
except ImportError:
    chat_member = None
    CHAT_MEMBER_AVAILABLE = False

# ✅ قائمة القنوات الجديدة (module — يُستدعى بـ register_channels_list_handlers(app))
try:
    from . import handlers_channels_list
    CHANNELS_LIST_AVAILABLE = True
except ImportError:
    handlers_channels_list = None
    CHANNELS_LIST_AVAILABLE = False

# FIX: زر صامت على رسائل أقدم من 48 ساعة — safe_edit fallback send
# تفاصيل المشكلة والحل في handlers/safe_edit_fix.py
# التثبيت هنا لأن handlers_callback مُستورد بالكامل أعلاه،
# وكل مواضع الاستدعاء تقرأ الدالة من module global وقت الاستدعاء.
try:
    from . import safe_edit_fix as _safe_edit_fix
    from . import handlers_callback as _hc_fix
    try:
        from . import callback_security as _cs_fix
    except Exception:
        _cs_fix = None
    _safe_edit_fix.install(_hc_fix, _cs_fix)
except Exception:
    pass

# FIX: رفع ملف النسخة الاحتياطية — حالة WAIT_BACKUP_FILE لم تكن معالجة
# في أي مكان → "⚠️ حالة غير مدعومة: WAIT_BACKUP_FILE / تم إلغاء العملية".
# تفاصيل المشكلة والحل في handlers/backup_upload_fix.py
# التثبيت هنا لأن bot.py يقرأ MessageHandlers.handle_private عند تسجيل
# المعالجات (بعد هذا الاستيراد) فيتسلسل: timing ← هذا الغلاف ← الأصلي.
try:
    from . import backup_upload_fix as _backup_upload_fix
    from . import handlers_message as _hm_fix
    _backup_upload_fix.install(_hm_fix)
except Exception:
    pass

# قائمة بجميع الكلاسات المصدرة
__all__ = [
    "CommandHandlers",
    "CallbackHandlers",
    "MessageHandlers",
    "chat_member",
    "handlers_channels_list",
]


def get_all_handlers():
    """
    إرجاع قاموس بجميع معالجات البوت.
    """
    return {
        "command": CommandHandlers,
        "callback": CallbackHandlers,
        "message": MessageHandlers,
        "chat_member": chat_member,
        "channels_list": handlers_channels_list,
    }
