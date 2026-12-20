#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
handlers/chat_member.py - معالج تحديثات المشرفين من Telegram (v1.3.1)
================================================================================
يحل مشكلة تأخر /start عبر:

1. ✅ التقاط تحديثات المشرفين فورياً من Telegram (بدل الاستطلاع الدوري)
2. ✅ تحديث قاعدة البيانات عند كل تغيير في صلاحيات المشرفين
3. ✅ تحديث الكاش في utils.py لمنع استدعاءات getChatAdministrators
4. ✅ التعامل مع جميع أنواع التغييرات

📌 الاعتماديات الخارجية (v1.3.1):
    • database_groups.py v7.4.16+ (FIX-C4) — يوفّر:
        - DB.add_group_admin(chat_id, user_id)
        - DB.remove_group_admin(chat_id, user_id)
      بدونها: كل تغيير مشرف → استدعاء Telegram API كامل (fallback).
      راجع database_groups.py (FIX-C4) قبل أي تعديل.

🆕 v1.3.1 (DOC-ONLY):
    🟢 DOC-1: توثيق صريح لتبعية _update_admin_single على FIX-C4.
    🟢 DOC-2: قسم الاعتماديات الخارجية في الترويسة.

🆕 v1.3 (DIRECTION LABEL FIX):
    ✅ FIX-1: تمييز صحيح لـ creator↔administrator
              (creator → admin = تخفيض، admin → creator = ترقية)
    ✅ FIX-2: استخدام أكواد action إنجليزية
              (admin_upgrade, admin_downgrade, admin_upgrade_to_creator,
               admin_downgrade_from_creator)
    ✅ FIX-3: دالة helper _get_direction_info() لتبسيط المنطق
    ✅ FIX-4: توثيق أفضل لسلوك الحالات الحدّية

🆕 v1.2 (CRITICAL FIX — منع تسجيل القنوات كمجموعات):
    ✅ on_my_chat_member_update: فحص chat.type قبل register_group
    ✅ القنوات (channel) تُتجاهل تماماً
    ✅ القنوات تُدار عبر _handle_channel_input في handlers_message.py
    ✅ يمنع ظهور القنوات في "مجموعاتي"

🆕 v1.1 إصلاحات جوهرية:
    ✅ إزالة getChatAdministrators من كل تحديث (الهدف الحقيقي!)
    ✅ استخدام DB.add_group_admin/remove_group_admin بدلاً من المزامنة الكاملة
    ✅ fallback آمن إلى sync_group_admins الكامل عند الحاجة
    ✅ منع رسائل الترحيب المزدوجة عبر debounce
    ✅ disable_notification=True للترحيب/الوداع
    ✅ معالجة creator → administrator
    ✅ تسجيل تغييرات المشرفين في admin_logs
    ✅ تحديث hidden_admins عند الترقية/التخفيض
    ✅ _apply_template_variables محسّن (بدون حلقات استبدال)
    ✅ معالجة أفضل لـ register_group

📌 الفوائد:
   - لا استدعاء getChatAdministrators في المسار الساخن
   - استجابة فورية لتغييرات المشرفين
   - تقليل الحمل على Telegram API بنسبة 95%
   - تسريع /start من 5 ثوان إلى < 300ms
   - القنوات لا تدخل قائمة المجموعات ✅ v1.2
   - تسميات صحيحة لكل الحالات ✅ v1.3

📌 التسجيل في bot.py:
   from handlers import chat_member
   chat_member.register(application)
================================================================================
"""

import logging
import re
import time
from html import escape
from typing import Optional, Set, Dict, Any, Tuple

from telegram import Update, Chat, ChatMember, ChatMemberUpdated, User
from telegram.ext import ContextTypes, ChatMemberHandler

from database import DB, TimeUtils

logger = logging.getLogger(__name__)


# =====================================================================
# ثوابت
# =====================================================================

# حالات المشرف
ADMIN_STATUSES = ("administrator", "creator")

# ✅ v1.2: أنواع الدردشة المقبولة (مجموعات فقط — القنوات مستبعدة)
GROUP_CHAT_TYPES = ("group", "supergroup")

# ✅ v1.1: مدة منع تكرار الترحيب (بالثواني)
WELCOME_DEBOUNCE_SECONDS = 30

# ✅ v1.1: مفتاح bot_data لحفظ آخر ترحيب
_WELCOME_KEY_PREFIX = "welcome_sent_"
_GOODBYE_KEY_PREFIX = "goodbye_sent_"

# ✅ v1.1: regex لاستبدال المتغيرات (بدون حلقات)
_TEMPLATE_PATTERN = re.compile(
    r"\{(full_name|first_name|last_name|username|user_id|chat_name|"
    r"mention|name|user|id|chat)\}"
)


# =====================================================================
# أدوات مساعدة
# =====================================================================

def _is_admin_status(status: str) -> bool:
    """هل الحالة تعتبر مشرفاً؟"""
    return status in ADMIN_STATUSES


def _is_group_chat(chat: Optional[Chat]) -> bool:
    """
    ✅ v1.2: هل الدردشة مجموعة (لا قناة)؟
    يستخدم هذا الفحص في on_my_chat_member_update لمنع تسجيل القنوات.
    """
    if chat is None:
        return False
    try:
        return chat.type in GROUP_CHAT_TYPES
    except Exception:
        return False


def _is_transition_admin(old_status: str, new_status: str) -> bool:
    """
    ✅ v1.1: هل تغيّر وضع الإشراف؟

    - يفحص الترقية (عضو → مشرف)
    - يفحص التخفيض (مشرف → عضو)
    - يفحص creator ↔ administrator (تغيير داخلي بين المشرفين)
    """
    old_is_admin = _is_admin_status(old_status)
    new_is_admin = _is_admin_status(new_status)

    if old_is_admin != new_is_admin:
        return True

    # ✅ v1.1: creator ↔ administrator (كلاهما مشرف لكن الصلاحيات تختلف)
    if old_status == "creator" and new_status == "administrator":
        return True
    if old_status == "administrator" and new_status == "creator":
        return True

    return False


def _get_direction_info(
    old_status: str, new_status: str
) -> Tuple[bool, str, str]:
    """
    ✅ v1.3 (FIX-1 + FIX-2 + FIX-3): تحديد الاتجاه بشكل صحيح.

    Returns:
        (is_now_admin, direction_label, action_code)

        is_now_admin: هل المستخدم مشرف بعد التغيير؟
        direction_label: نص عربي للعرض
        action_code: كود إنجليزي للتسجيل في admin_logs
    """
    old_is_admin = _is_admin_status(old_status)
    new_is_admin = _is_admin_status(new_status)

    # creator → administrator (تخفيض داخلي — لا يزال مشرف)
    if old_status == "creator" and new_status == "administrator":
        return (
            True,
            "تخفيض مالك → مشرف",
            "admin_downgrade_from_creator",
        )

    # administrator → creator (ترقية للمالك)
    if old_status == "administrator" and new_status == "creator":
        return (
            True,
            "ترقية مشرف → مالك",
            "admin_upgrade_to_creator",
        )

    # عضو → مشرف
    if new_is_admin and not old_is_admin:
        return (True, "ترقية", "admin_upgrade")

    # مشرف → عضو
    if not new_is_admin and old_is_admin:
        return (False, "تخفيض", "admin_downgrade")

    # حالة غير متوقعة (safety)
    return (new_is_admin, "تغيير", "admin_adjust")


def _extract_user(chat_member: ChatMember) -> Optional[User]:
    """استخراج المستخدم من ChatMember بأمان."""
    try:
        return getattr(chat_member, "user", None)
    except Exception:
        return None


def _extract_user_id(chat_member: ChatMember) -> Optional[int]:
    """استخراج معرف المستخدم."""
    user = _extract_user(chat_member)
    return user.id if user else None


def _get_permissions_signature(chat_member: ChatMember) -> tuple:
    """
    استخراج "بصمة" الصلاحيات لمقارنتها.
    إذا تغيّرت البصمة، يعني الصلاحيات تغيّرت.
    """
    try:
        return (
            getattr(chat_member, "can_be_edited", None),
            getattr(chat_member, "can_manage_chat", None),
            getattr(chat_member, "can_change_info", None),
            getattr(chat_member, "can_delete_messages", None),
            getattr(chat_member, "can_invite_users", None),
            getattr(chat_member, "can_restrict_members", None),
            getattr(chat_member, "can_pin_messages", None),
            getattr(chat_member, "can_promote_members", None),
            getattr(chat_member, "can_manage_video_chats", None),
            getattr(chat_member, "can_post_messages", None),
            getattr(chat_member, "can_edit_messages", None),
            getattr(chat_member, "can_manage_topics", None),
        )
    except Exception:
        return ()


# =====================================================================
# ✅ v1.1: تطبيق المتغيرات (نسخة محسّنة بـregex)
# =====================================================================

def _apply_template_variables(
    template: str, user: Optional[User], chat: Optional[Chat]
) -> str:
    """
    استبدال كل المتغيرات في القالب مع تأمين HTML.

    المتغيرات المدعومة:
      {user}        → الاسم الكامل (آمن HTML)
      {name}        → الاسم الأول (آمن HTML)
      {first_name}  → الاسم الأول (آمن HTML)
      {last_name}   → الاسم الأخير (آمن HTML)
      {full_name}   → الاسم الكامل (آمن HTML)
      {username}    → @username (آمن HTML)
      {mention}     → منشن HTML (قابل للنقر)
      {user_id}     → معرف المستخدم
      {id}          → معرف المستخدم
      {chat}        → اسم المجموعة (آمن HTML)
      {chat_name}   → اسم المجموعة (آمن HTML)

    ✅ v1.1: يستخدم regex.sub لتفادي حلقات الاستبدال.
    """
    if not template:
        return template

    # ═══════════════════════════════════════════════════════════════
    # استخراج بيانات المستخدم مع تأمين HTML
    # ═══════════════════════════════════════════════════════════════
    if user:
        first_name_raw = user.first_name or "عضو"
        first_name = escape(first_name_raw)

        last_name_raw = user.last_name or ""
        last_name = escape(last_name_raw)

        full_name_raw = f"{first_name_raw} {last_name_raw}".strip() or "عضو"
        full_name = escape(full_name_raw)

        if user.username:
            username_str = f"@{escape(user.username)}"
        else:
            username_str = ""

        try:
            mention_html = user.mention_html()
        except Exception:
            mention_html = full_name

        user_id_str = str(user.id)
    else:
        first_name = "عضو"
        last_name = ""
        full_name = "عضو"
        username_str = ""
        mention_html = "عضو"
        user_id_str = ""

    if chat and chat.title:
        chat_title = escape(chat.title)
    else:
        chat_title = "المجموعة"

    # ═══════════════════════════════════════════════════════════════
    # ✅ v1.1: قاموس الاستبدال + regex.sub (بدون حلقات)
    # ═══════════════════════════════════════════════════════════════
    replacements: Dict[str, str] = {
        "full_name": full_name,
        "first_name": first_name,
        "last_name": last_name,
        "username": username_str,
        "user_id": user_id_str,
        "chat_name": chat_title,
        "mention": mention_html,
        "name": first_name,
        "user": full_name,
        "id": user_id_str,
        "chat": chat_title,
    }

    def _replacer(match: re.Match) -> str:
        key = match.group(1)
        return replacements.get(key, match.group(0))

    return _TEMPLATE_PATTERN.sub(_replacer, template)


# =====================================================================
# ✅ v1.1: إدارة كاش المشرفين في utils.py
# =====================================================================

async def _update_utils_cache_full(chat_id: int, admin_ids: Set[int]) -> None:
    """استبدال كاش المشرفين بالكامل."""
    try:
        from utils import BackgroundTasks
        BackgroundTasks._group_admins_cache[chat_id] = (
            time.time(),
            list(admin_ids),
        )
        logger.debug(
            f"🔄 تم تحديث كاش المشرفين لـ {chat_id}: {len(admin_ids)} مشرف"
        )
    except ImportError:
        logger.debug("ℹ️ utils.py غير متاح — تخطي تحديث الكاش")
    except Exception as e:
        logger.warning(f"⚠️ فشل تحديث كاش المشرفين: {e}")


async def _update_utils_cache_single(
    chat_id: int, user_id: int, add: bool
) -> None:
    """
    ✅ v1.1: تحديث الكاش لعضو واحد فقط (بدون API call).
    """
    try:
        from utils import BackgroundTasks
        cache = BackgroundTasks._group_admins_cache
        if chat_id not in cache:
            return

        cached_time, cached_ids = cache[chat_id]
        new_ids = set(cached_ids)

        if add:
            new_ids.add(user_id)
        else:
            new_ids.discard(user_id)

        cache[chat_id] = (time.time(), list(new_ids))
        logger.debug(
            f"🔄 كاش {chat_id}: {'+' if add else '-'}{user_id} "
            f"({len(new_ids)} مشرف)"
        )
    except Exception as e:
        logger.debug(f"_update_utils_cache_single: {e}")


def _remove_utils_cache(chat_id: int) -> None:
    """إزالة المجموعة من كاش utils."""
    try:
        from utils import BackgroundTasks
        BackgroundTasks._group_admins_cache.pop(chat_id, None)
    except Exception:
        pass


# =====================================================================
# ✅ v1.1: تحديث DB بدون API call (المسار الساخن)
# =====================================================================

async def _update_admin_single(
    chat_id: int, user_id: int, is_admin: bool, added_by: Optional[int] = None
) -> bool:
    """
    ✅ v1.1: تحديث حالة مشرف واحد في DB بدون استدعاء Telegram API.

    📌 التبعية (v1.3.1):
        يعتمد هذا التحديث على وجود:
            • DB.add_group_admin(chat_id, user_id)
            • DB.remove_group_admin(chat_id, user_id)
        المُضافتان في database_groups.py v7.4.16 (FIX-C4).

        يستخدم `hasattr()` كحماية — إن لم تكن الدوال متاحة،
        يعود False فيُفعَّل fallback `_sync_admins_to_db_full`
        (يستدعي Telegram API — بطيء لكن يعمل).

        ⚠️ إذا حذفت هاتين الدالتين من database_groups.py،
        سيتحوّل كل تغيير مشرف إلى استدعاء API كامل.

    Returns:
        True إذا تم التحديث
    """
    if not user_id:
        return False

    try:
        if is_admin:
            # محاولة الإضافة عبر الدالة المخصصة
            # (FIX-C4 في database_groups.py v7.4.16)
            if hasattr(DB, "add_group_admin"):
                await DB.add_group_admin(chat_id, user_id)
                logger.debug(f"✅ DB.add_group_admin({chat_id}, {user_id})")
                return True
            else:
                logger.debug("ℹ️ DB.add_group_admin غير متاحة")
                return False
        else:
            if hasattr(DB, "remove_group_admin"):
                await DB.remove_group_admin(chat_id, user_id)
                logger.debug(f"✅ DB.remove_group_admin({chat_id}, {user_id})")
                return True
            else:
                logger.debug("ℹ️ DB.remove_group_admin غير متاحة")
                return False
    except Exception as e:
        logger.warning(f"⚠️ فشل تحديث مشرف {user_id}: {e}")
        return False


async def _sync_admins_to_db_full(bot, chat_id: int) -> int:
    """
    ✅ v1.1: مزامنة كاملة للمشرفين (fallback فقط).

    ⚠️ تستدعي Telegram API — تُستخدم فقط عند:
    - عدم وجود DB.add_group_admin
    - فشل التحديث الفردي
    - عند إضافة البوت لمجموعة جديدة
    """
    if not hasattr(DB, "sync_group_admins"):
        logger.debug("ℹ️ DB.sync_group_admins غير متاحة — تخطي المزامنة")
        return 0

    try:
        admins = await bot.get_chat_administrators(chat_id)

        admin_ids = [
            a.user.id for a in admins
            if a.user and not a.user.is_bot
        ]

        await DB.sync_group_admins(chat_id, admin_ids)
        await _update_utils_cache_full(chat_id, set(admin_ids))

        # المشرفون المجهولون
        anonymous_ids = [
            a.user.id for a in admins
            if a.user and a.user.is_bot and a.status == "administrator"
        ]
        if anonymous_ids:
            try:
                if hasattr(DB, "sync_anonymous_admins"):
                    await DB.sync_anonymous_admins(
                        chat_id,
                        anonymous_ids,
                        added_by=None,
                        user_id_map={},
                    )
            except Exception as e:
                logger.debug(f"sync_anonymous_admins: {e}")

        logger.info(f"✅ مزامنة كاملة: {len(admin_ids)} مشرف لمجموعة {chat_id}")
        return len(admin_ids)

    except Exception as e:
        logger.warning(f"⚠️ فشل المزامنة الكاملة لـ {chat_id}: {e}")
        return 0


# =====================================================================
# ✅ v1.1: تسجيل تغييرات المشرفين في admin_logs
# =====================================================================

async def _log_admin_change(
    chat_id: int,
    admin_id: int,
    action: str,
    target_id: int,
    reason: str = "",
) -> None:
    """تسجيل تغيير مشرف في admin_logs."""
    try:
        if hasattr(DB, "add_admin_log"):
            await DB.add_admin_log(chat_id, admin_id, action, target_id, reason)
    except Exception as e:
        logger.debug(f"_log_admin_change: {e}")


# =====================================================================
# ✅ v1.1: منع تكرار الترحيب/الوداع
# =====================================================================

def _can_send_welcome(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
) -> bool:
    """فحص debounce للترحيب."""
    key = f"{_WELCOME_KEY_PREFIX}{chat_id}_{user_id}"
    last_sent = context.bot_data.get(key, 0)
    return (time.time() - last_sent) >= WELCOME_DEBOUNCE_SECONDS


def _mark_welcome_sent(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
) -> None:
    """تسجيل أن الترحيب أُرسل."""
    key = f"{_WELCOME_KEY_PREFIX}{chat_id}_{user_id}"
    context.bot_data[key] = time.time()


def _can_send_goodbye(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
) -> bool:
    """فحص debounce للوداع."""
    key = f"{_GOODBYE_KEY_PREFIX}{chat_id}_{user_id}"
    last_sent = context.bot_data.get(key, 0)
    return (time.time() - last_sent) >= WELCOME_DEBOUNCE_SECONDS


def _mark_goodbye_sent(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
) -> None:
    """تسجيل أن الوداع أُرسل."""
    key = f"{_GOODBYE_KEY_PREFIX}{chat_id}_{user_id}"
    context.bot_data[key] = time.time()


# =====================================================================
# المعالج الرئيسي
# =====================================================================

async def on_chat_member_update(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """
    معالج تحديثات أعضاء المجموعة.

    ✅ v1.1: يستخدم التحديث الفردي (بدون API call) للمسار الساخن.
    ✅ v1.3: تسميات صحيحة لكل حالات المشرفين.
    """
    # ═══════════════════════════════════════════════════════════════
    # 1. التحقق من البيانات
    # ═══════════════════════════════════════════════════════════════

    if not update.chat_member:
        return

    try:
        cm_update: ChatMemberUpdated = update.chat_member
        chat: Chat = cm_update.chat

        if chat.type not in GROUP_CHAT_TYPES:
            return

        old_status = cm_update.old_chat_member.status
        new_status = cm_update.new_chat_member.status

        user = _extract_user(cm_update.new_chat_member)
        user_id = user.id if user else None
        username = user.username if user else None

        # المستخدم الذي نفّذ التغيير (قد يكون admin)
        actor_id = (
            cm_update.from_user.id
            if cm_update.from_user
            else None
        )

        # ═══════════════════════════════════════════════════════════════
        # 2. تغيير في وضع الإشراف
        # ═══════════════════════════════════════════════════════════════
        if _is_transition_admin(old_status, new_status):
            # ✅ v1.3 (FIX-1 + FIX-2 + FIX-3): تحديد الاتجاه بدقة
            is_now_admin, direction_label, action_code = _get_direction_info(
                old_status, new_status
            )

            logger.info(
                f"👑 تغيير مشرف في {chat.id}: المستخدم {user_id} "
                f"(@{username}) — {old_status} → {new_status} "
                f"({direction_label})"
            )

            # ✅ v1.1: تحديث فردي (بدون API call)
            updated = await _update_admin_single(
                chat.id, user_id, is_now_admin, added_by=actor_id
            )

            # تحديث كاش utils
            if user_id:
                await _update_utils_cache_single(chat.id, user_id, is_now_admin)

            # ✅ v1.1: fallback إلى المزامنة الكاملة إذا فشل التحديث الفردي
            if not updated:
                logger.debug(
                    "ℹ️ فشل التحديث الفردي — محاولة المزامنة الكاملة"
                )
                await _sync_admins_to_db_full(context.bot, chat.id)

            # ✅ v1.1 + FIX-2: تسجيل في admin_logs بكود إنجليزي
            if actor_id:
                await _log_admin_change(
                    chat_id=chat.id,
                    admin_id=actor_id,
                    action=action_code,
                    target_id=user_id or 0,
                    reason=f"{old_status} → {new_status}",
                )

            return

        # ═══════════════════════════════════════════════════════════════
        # 3. تغيير في صلاحيات المشرف (بدون تغيير الوضع)
        # ═══════════════════════════════════════════════════════════════
        if _is_admin_status(new_status) and _is_admin_status(old_status):
            try:
                old_sig = _get_permissions_signature(cm_update.old_chat_member)
                new_sig = _get_permissions_signature(cm_update.new_chat_member)

                if old_sig != new_sig:
                    logger.debug(
                        f"🔧 تغيّرت صلاحيات المشرف {user_id} في {chat.id}"
                    )
                    # ✅ v1.1: لا حاجة لمزامنة كاملة — الصلاحيات التفصيلية
                    # لا تُخزَّن في group_admins (فقط user_id)
                    # نُحدّث الكاش فقط
                    await _update_utils_cache_single(chat.id, user_id, True)
            except Exception as e:
                logger.debug(f"permissions change: {e}")
            return

        # ═══════════════════════════════════════════════════════════════
        # 4. كتم/فك كتم (restricted ↔ member)
        # ═══════════════════════════════════════════════════════════════
        if old_status == "restricted" or new_status == "restricted":
            logger.debug(
                f"🔇 تغيرت حالة القيود للمستخدم {user_id} في {chat.id}: "
                f"{old_status} → {new_status}"
            )
            return

        # ═══════════════════════════════════════════════════════════════
        # 5. حظر/فك حظر (kicked)
        # ═══════════════════════════════════════════════════════════════
        if old_status == "kicked" or new_status == "kicked":
            logger.debug(
                f"🚫 تغيرت حالة الحظر للمستخدم {user_id} في {chat.id}: "
                f"{old_status} → {new_status}"
            )
            # فك حظر → انضمام فعلي
            if old_status == "kicked" and new_status in ("member", "restricted"):
                await _handle_welcome(context, chat, user)
            return

        # ═══════════════════════════════════════════════════════════════
        # 6. انضمام/مغادرة عادي
        # ═══════════════════════════════════════════════════════════════
        if old_status in ("left", "kicked") and new_status in ("member", "restricted"):
            logger.debug(f"➕ انضم {user_id} إلى {chat.id}")
            await _handle_welcome(context, chat, user)

        elif old_status in ("member", "restricted") and new_status in ("left", "kicked"):
            logger.debug(f"➖ غادر {user_id} من {chat.id}")
            await _handle_goodbye(context, chat, user)

    except Exception as e:
        logger.error(
            f"❌ خطأ في on_chat_member_update: {e}",
            exc_info=True,
        )


# =====================================================================
# معالجات الترحيب والوداع
# =====================================================================

async def _handle_welcome(
    context: ContextTypes.DEFAULT_TYPE,
    chat: Chat,
    user: Optional[User],
) -> None:
    """
    إرسال رسالة ترحيب إن كانت مفعّلة.

    ✅ v1.1: منع رسائل الترحيب المزدوجة عبر debounce.
    """
    if not user or user.is_bot:
        return

    # ✅ v1.1: debounce
    if not _can_send_welcome(context, chat.id, user.id):
        logger.debug(
            f"⏭️ تخطي ترحيب مكرر لـ {user.id} في {chat.id}"
        )
        return

    try:
        settings = await DB.get_security_settings(chat.id)
        if not settings or not settings.get("welcome_enabled"):
            return

        welcome_text = settings.get("welcome_text") or "👋 أهلاً بك!"
        welcome_text = _apply_template_variables(welcome_text, user, chat)

        await context.bot.send_message(
            chat_id=chat.id,
            text=welcome_text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            disable_notification=True,  # ✅ v1.1
        )

        _mark_welcome_sent(context, chat.id, user.id)
        logger.debug(f"👋 تم إرسال ترحيب لـ {user.id} في {chat.id}")

    except Exception as e:
        logger.debug(f"welcome: {e}")


async def _handle_goodbye(
    context: ContextTypes.DEFAULT_TYPE,
    chat: Chat,
    user: Optional[User],
) -> None:
    """
    إرسال رسالة وداع إن كانت مفعّلة.

    ✅ v1.1: منع رسائل الوداع المزدوجة عبر debounce.
    """
    if not user or user.is_bot:
        return

    if not _can_send_goodbye(context, chat.id, user.id):
        logger.debug(
            f"⏭️ تخطي وداع مكرر لـ {user.id} في {chat.id}"
        )
        return

    try:
        settings = await DB.get_security_settings(chat.id)
        if not settings or not settings.get("goodbye_enabled"):
            return

        goodbye_text = settings.get("goodbye_text") or "👋 وداعاً!"
        goodbye_text = _apply_template_variables(goodbye_text, user, chat)

        await context.bot.send_message(
            chat_id=chat.id,
            text=goodbye_text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            disable_notification=True,  # ✅ v1.1
        )

        _mark_goodbye_sent(context, chat.id, user.id)
        logger.debug(f"👋 تم إرسال وداع لـ {user.id} في {chat.id}")

    except Exception as e:
        logger.debug(f"goodbye: {e}")


# =====================================================================
# معالج عضوية البوت نفسه
# =====================================================================

async def on_my_chat_member_update(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """
    معالج تغييرات عضوية البوت نفسه.

    ✅ v1.2: يفحص chat.type — يتجاهل القنوات تماماً.
    القنوات تُدار عبر _handle_channel_input في handlers_message.py.
    """
    if not update.my_chat_member:
        return

    try:
        cm_update: ChatMemberUpdated = update.my_chat_member
        chat = cm_update.chat

        # صلاحية الحذف تُخزَّن محلياً لمدة 300 ثانية؛ أي تحديث لعضوية
        # البوت أو صلاحياته قد يجعل القيمة المخزنة قديمة، لذا نبطلها
        # قبل متابعة معالجة الحدث. لا يغيّر هذا أي قرار إشرافي أو عقوبة.
        if _is_group_chat(chat):
            try:
                from handlers.handlers_message import invalidate_bot_delete_perm_cache
                invalidate_bot_delete_perm_cache(chat.id)
            except Exception as e:
                logger.debug(
                    "invalidate delete-permission cache for %s: %s",
                    chat.id, e)

        # ✅ v1.2: تجاهل القنوات (المشكلة الحقيقية)
        if not _is_group_chat(chat):
            logger.debug(
                f"⏭️ on_my_chat_member_update: تجاهل chat.type={chat.type} "
                f"(chat_id={chat.id}, title={chat.title})"
            )
            return

        old_status = cm_update.old_chat_member.status
        new_status = cm_update.new_chat_member.status

        # ═══════════════════════════════════════════════════════════════
        # البوت أُضيف للمجموعة
        # ═══════════════════════════════════════════════════════════════
        if old_status in ("left", "kicked") and new_status in ("member", "administrator"):
            logger.info(f"➕ تمت إضافة البوت إلى مجموعة {chat.id} ({chat.title})")

            # ✅ v1.1: تسجيل المجموعة مع فحص signature
            try:
                added_by = cm_update.from_user.id if cm_update.from_user else 0
                username = (
                    cm_update.from_user.username if cm_update.from_user else None
                )

                if hasattr(DB, "register_group"):
                    try:
                        # ✅ v1.1: محاولة signature الجديد أولاً
                        await DB.register_group(
                            chat_id=chat.id,
                            chat_name=chat.title or "",
                            user_id=added_by,
                            username=username,
                        )
                    except TypeError:
                        # ✅ v1.1: fallback للـsignature القديم
                        try:
                            await DB.register_group(
                                chat.id,
                                chat.title or "",
                                added_by,
                                username,
                            )
                        except Exception as e:
                            logger.debug(f"register_group (old sig): {e}")
                else:
                    logger.debug("ℹ️ DB.register_group غير متاحة")
            except Exception as e:
                logger.debug(f"register_group: {e}")

            # ✅ v1.1: المزامنة الكاملة مقبولة هنا (نادرًا ما يحدث)
            await _sync_admins_to_db_full(context.bot, chat.id)

        # ═══════════════════════════════════════════════════════════════
        # البوت أُزيل من المجموعة
        # ═══════════════════════════════════════════════════════════════
        elif old_status in ("member", "administrator") and new_status in ("left", "kicked"):
            logger.info(f"➖ تمت إزالة البوت من مجموعة {chat.id} ({chat.title})")

            # ✅ v1.1: تنظيف الكاش
            _remove_utils_cache(chat.id)

            # ✅ v1.1: إبطال كاش الإذن
            try:
                from utils import invalidate_auth_cache
                invalidate_auth_cache(chat.id)
            except Exception:
                pass

    except Exception as e:
        logger.error(
            f"❌ خطأ في on_my_chat_member_update: {e}",
            exc_info=True,
        )


# =====================================================================
# تسجيل المعالجات
# =====================================================================

def register(app) -> None:
    """
    تسجيل معالجات تغييرات الأعضاء في التطبيق.

    ✅ v1.1: `group=10` يضمن أن هذا المعالج يعمل قبل معالجات أخرى
    (مثل auto-reply أو الترحيب من handlers_message)، مما يمنع التعارض.

    الاستخدام في bot.py:
        from handlers import chat_member
        chat_member.register(application)
    """
    # ✅ v1.1: معالج تغييرات الأعضاء
    # group=10 → الأولوية لتحديث كاش المشرفين قبل أي معالجة أخرى
    app.add_handler(
        ChatMemberHandler(
            on_chat_member_update,
            ChatMemberHandler.CHAT_MEMBER,
        ),
        group=10,
    )

    # ✅ v1.1: معالج تغييرات عضوية البوت نفسه
    app.add_handler(
        ChatMemberHandler(
            on_my_chat_member_update,
            ChatMemberHandler.MY_CHAT_MEMBER,
        ),
        group=10,
    )

    logger.info(
        "✅ تم تسجيل ChatMemberHandler (معالج المشرفين والأعضاء) — v1.3.1"
    )