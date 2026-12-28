#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
database_tables.py — إنشاء الجداول والفهارس لكل قواعد البيانات (v7.9.16)
================================================================================
🆕 v7.9.16 (FIX-HYPERTABLE-SERIAL-RESTORE):

  🔴 FIX-HYPERTABLE-SERIAL-RESTORE (CRITICAL):
      إصلاح جذري لثغرة في _dehypertable_one_postgres كانت تسبب
      NotNullViolationError على admin_logs.id بعد التحويل.

      المشكلة:
        CREATE TABLE {tmp} (LIKE {table} INCLUDING ALL) ينسخ DEFAULT
        nextval('{table}_id_seq') لكنه لا ينشئ sequence جديد.
        ثم DROP TABLE {table} CASCADE يقتل الـ sequence القديم
        (لأنه OWNED BY العمود). بعد RENAME، الجدول الجديد يشير
        لتسلسل ميت → DEFAULT لا يعمل → id يصبح NULL عند كل INSERT
        → asyncpg.exceptions.NotNullViolationError.

      الحل:
        بعد transaction الـ dehypertable، نتحقق من عمود id:
          ① هل يوجد DEFAULT؟
          ② هل الـ sequence المُشار إليه حي فعلاً في pg_class؟
        إن لم يتحقق الشرطان:
          - CREATE SEQUENCE IF NOT EXISTS {table}_id_seq
          - ALTER SEQUENCE ... OWNED BY {table}.id
          - ALTER TABLE ... ALTER COLUMN id SET DEFAULT nextval(...)
          - SELECT setval(...) بمزامنة MAX(id) لمنع التصادم

      الطبقات الدفاعية:
        • v7.9.16 (هذا الملف): إصلاح فوري بعد dehypertable
        • v7.7.75 (database.py): SERIAL-AUDIT على 22 جدول في كل إقلاع
        • FIX-DB39 (_ensure_serial_columns_postgres): شبكة أمان أخيرة

  ✅ محفوظ من v7.9.15:
      - FIX-BROKEN-HYPERTABLES (تحويل 4 جداول مشوّهة)
      - FIX-IDX-AR-USAGE (حذف idx_ar_usage)
      - FIX-REDUNDANT-INDEXES (حذف 21 فهرس مكرر/prefix)
      - EXPECTED_INDEX_COUNT=60

  ✅ محفوظ من v7.9.14:
      - FIX-MV-ANALYZE-1/2/3 (فصل VACUUM/ANALYZE على MV، pg_version cache)

  ✅ محفوظ من v7.9.13..v7.9.4:
      - FIX-DSS-CREATE, FIX-TEXT-HASH-DEFAULT, FIX-WELCOME-DEFAULTS
      - BUG-1..6, M-1,2,4,5,8
      - FIX-C10, FIX-C12b, FIX-SW-1
      - كل التحسينات السابقة

🔴 v7.9.10 (AUDIT-REMEDIATION — 6 BUGs + 5 M-issues) — محفوظ:
  🔴 BUG-1..6, M-1,2,4,5,8.
🆕 v7.9.9, v7.9.8, 🔴 v7.9.7, 🆕 v7.9.6, v7.9.5, v7.9.4 — محفوظ.
================================================================================
"""

__version__ = "7.9.17"

import asyncio
import logging
import os
import re
from datetime import datetime, timezone, timedelta

# v5.7.32 SQL_INJECTION_FIX: column/table name validation
import re as _re_sql_fix
_COL_SQL_FIX_RE = _re_sql_fix.compile(r'^[a-zA-Z_][a-zA-Z0-9_]*$')

def _validate_col(name):
    if _COL_SQL_FIX_RE.match(str(name)):
        return name
    raise ValueError("Invalid column/table name: " + repr(name))


# =====================================================================
# 0. ثوابت
# =====================================================================

CURRENT_SCHEMA_VERSION = 30

CLEANUP_ANONYMOUS_BOT_IDS = (1087968824, 136817688)

MAINTENANCE_INTERVAL_SECONDS = 86400

VACUUM_INTER_TABLE_DELAY_SECONDS = 0.05

ADMIN_LOGS_RETENTION_DAYS = 30
ADMIN_LOGS_MAX_ROWS = 5000
REMOVED_CHANNELS_GRACE_DAYS = 30

CONCURRENT_INDEX_MIN_ROWS = 10000

STARTUP_MAINTENANCE_COOLDOWN_SECONDS = 6 * 3600

# 🟢 v7.9.14 FIX-MV-ANALYZE-3: pg_version يُقرأ مرة واحدة
_PG_VERSION_CACHE: dict = {}

# 🆕 v7.9.15 FIX-BROKEN-HYPERTABLES: الجداول التي يجب dehypertable
_DEHYPERTABLE_TARGETS = (
    "auto_blocked_sources",
    "auto_reply_settings",
    "admin_logs",
    "bot_addition_log",
)

_DEHYPERTABLE_FLAG_KEY = "dehypertable_v1_done"

# ═══════════════════════════════════════════════════════════════════════
# الفهارس الحرجة على الجداول الصغيرة — تُنشأ متزامناً قبل أي شيء
# ═══════════════════════════════════════════════════════════════════════
CRITICAL_SMALL_TABLE_INDEXES = (
    ("bot_groups", "idx_bot_groups_added_by",
     "CREATE INDEX IF NOT EXISTS idx_bot_groups_added_by "
     "ON bot_groups(added_by)"),
    ("bot_groups", "idx_groups_banned",
     "CREATE INDEX IF NOT EXISTS idx_groups_banned "
     "ON bot_groups(banned)"),
    ("bot_groups", "idx_bot_groups_log_channel",
     "CREATE INDEX IF NOT EXISTS idx_bot_groups_log_channel "
     "ON bot_groups(log_channel_id)"),
    ("bot_groups", "idx_bot_groups_banned_cover",
     "CREATE INDEX IF NOT EXISTS idx_bot_groups_banned_cover "
     "ON bot_groups(banned) INCLUDE (chat_id, chat_name, username)"),
    ("user_groups_link", "idx_user_groups_link_user_id",
     "CREATE INDEX IF NOT EXISTS idx_user_groups_link_user_id "
     "ON user_groups_link(user_id)"),
    ("group_admins", "idx_group_admins_user_chat",
     "CREATE INDEX IF NOT EXISTS idx_group_admins_user_chat "
     "ON group_admins(user_id, chat_id)"),
)

MAINTENANCE_TABLES = (
    "posts",
    "users",
    "auto_replies",
    "subscriptions",
    "user_channels",
    "user_penalties",
    "banned_words",
    "schedule",
    "admin_logs",
    "auto_blocked_sources",
    "mv_active_user_limits",
    "penalty_archive",
    "user_violations",
    "user_warnings",
    "sentiment_history",
    "payment_logs",
    "user_messages",
    "bot_addition_log",
)

SMALL_TABLES_FOR_AGGRESSIVE_AUTOVACUUM = (
    "auto_replies",
    "auto_reply_settings",
    "anonymous_admins",
    "last_publish",
    "user_groups_link",
    "user_points",
    "settings",
    "group_admins",
    "group_security",
    "hidden_owner_groups",
    "hidden_admins",
    "plans",
    "user_warnings",
    "bot_admins",
    "chat_locks",
    "group_rules",
    "schedule",
    "user_reminder_settings",
    "user_translation",
    "violation_penalties",
)

GROWING_TABLES_FOR_MODERATE_AUTOVACUUM = (
    "admin_logs",
    "user_violations",
    "banned_words",
    "user_penalties",
    "penalty_archive",
    "user_channels",
    "user_messages",
    "scheduled_posts",
    "sentiment_history",
    "payment_logs",
    "referrals",
    "referral_rewards",
    "contest_participants",
    "contest_winners",
    "gift_codes",
    "invoices",
    "bot_addition_log",
    "auto_blocked_sources",
    "support_tickets",
    "contests",
)

DEFAULT_SETTINGS = (
    ("publish_interval", "12"),
    ("auto_backup", "1"),
    ("last_ticket_number", "0"),
    ("last_backup", ""),
    ("last_startup_checks_at", ""),
    ("last_maintenance_at", ""),
)

# 🆕 v7.9.15: 82 - 22 = 60
# 🆕 v7.9.16: 60 → 61 (صافي +1):
#   +1 إعادة idx_group_security_chat (سبب أبطأ الاستعلامات)
#   -1 حذف idx_user_channels_user_id_only (subset زائد)
#   +1 إضافة idx_admin_logs_created (تسريع تنظيف admin_logs الدوري)
# 🆕 v7.9.17: 61 → 63 (+2):
#   +2 فهارس جزئية لـ user_channels WHERE removed_at IS NULL
#   (idx_user_channels_user_active_created + idx_user_channels_user_banned_active)
#   تُسرّع استعلامات "القنوات النشطة" بعد تفعيل soft-delete.
# 🆕 v7.9.19: 63 → 65 (+2):
#   +1 idx_bot_groups_added_by_cover (covering — #9,#10 في /slow_queries)
#   +1 idx_posts_counts_partial (فهرس جزئي — #3 في /slow_queries)
#   كلاهما يُسرّع استعلامات كانت 5.3s و 7.1s على التوالي.
EXPECTED_INDEX_COUNT = 65

COMMON_INDEXES = [
    # ─── users (6) ───
    ("users", "idx_users_banned", "users(banned)"),
    ("users", "idx_users_active_channel", "users(active_channel)"),
    ("users", "idx_users_auto_publish_banned", "users(auto_publish, banned)"),
    ("users", "idx_users_language", "users(language)"),
    ("users", "idx_users_subscription_end", "users(subscription_end)"),
    ("users", "idx_users_auto_recycle", "users(auto_recycle)"),

    # ─── user_channels (6) ───
    ("user_channels", "idx_user_channels_user_created",
     "user_channels(user_id, created_at DESC)"),
    ("user_channels", "idx_user_channels_user_banned",
     "user_channels(user_id, banned)"),
    ("user_channels", "idx_user_channels_banned_user",
     "user_channels(banned, user_id)"),
    ("user_channels", "idx_user_channels_removed_at",
     "user_channels(removed_at) WHERE removed_at IS NOT NULL"),
    # 🆕 v7.9.17 PERF-SD-1: فهرسان جزئيان لـ WHERE removed_at IS NULL
    # يخدمان استعلامات "القنوات النشطة" التي أصبحت Seq Scan بعد تفعيل
    # عمود removed_at. الفهرس الجزئي أصغر وأسرع لأنه يستثني الصفوف
    # المحذوفة ناعماً (الأغلبية الساحقة صفوف نشطة).
    #   - idx_user_channels_user_active_created:
    #       WHERE user_id=? AND removed_at IS NULL [ORDER BY created_at DESC]
    #       (database_channels_posts.py:668-672, 897-900, وغيرها)
    #   - idx_user_channels_user_banned_active:
    #       WHERE user_id=? AND banned=0 AND removed_at IS NULL
    #       (database_channels_posts.py:606-608, 1208, 1468, 1853)
    ("user_channels", "idx_user_channels_user_active_created",
     "user_channels(user_id, created_at DESC) "
     "WHERE removed_at IS NULL"),
    ("user_channels", "idx_user_channels_user_banned_active",
     "user_channels(user_id, banned) "
     "WHERE removed_at IS NULL"),
    # 🆕 v7.9.16: حُذف idx_user_channels_user_id_only (user_id WHERE banned=0)
    # كان subset من فهرسين أطول:
    #   - idx_user_channels_user_banned (user_id, banned) — يخدم WHERE user_id=? AND banned=?
    #   - idx_user_channels_user_created (user_id, created_at DESC) — يخدم ORDER BY
    # PostgreSQL prefix matching يجعل الفهرس الأطول كافياً. نُقل إلى
    # DEPRECATED_INDEXES ليُحذف بأمان من PostgreSQL عبر _drop_deprecated.

    # ─── posts (5) ───
    ("posts", "idx_posts_text_hash", "posts(text_hash)"),
    ("posts", "idx_posts_channel_pub_fail_created",
     "posts(channel_db_id, published, fail_count, created_at)"),
    ("posts", "idx_posts_channel_pub_at",
     "posts(channel_db_id, published, published_at)"),
    ("posts", "idx_posts_channel_unpub_fresh_created",
     "posts(channel_db_id, id) WHERE published = 0 "
     "AND (fail_count IS NULL OR fail_count < 3)"),
    ("posts", "idx_posts_channel_published_created",
     "posts(channel_db_id, published, created_at DESC)"),
    # 🆕 v7.9.19 PERF-POSTS-COUNTS: فهرس مخصص لـ CTE post_counts في
    # CHANNELS_TO_PUBLISH_SQL_PG (database_refactor_mixin.py:274).
    # الاستعلام #3 (7.1s): WITH post_counts AS (SELECT channel_db_id,
    # COUNT(*) FILTER (WHERE published=0 AND fail_count<3),
    # COUNT(*) FILTER (WHERE published=1) FROM posts WHERE published IN (0,1)
    # GROUP BY channel_db_id)
    # الفهرس الجزئي على (channel_db_id) WHERE published IN (0,1) يسمح
    # بـ Index-Only Scan أصغر بكثير (يتجاهل published=2,3,...) + GROUP BY
    # مرتب مسبقاً. النتيجة: Aggregate مباشر من الفهرس دون Heap scan.
    ("posts", "idx_posts_counts_partial",
     "posts(channel_db_id) WHERE published IN (0, 1)"),

    # ─── bot_groups (5) ───
    ("bot_groups", "idx_groups_banned", "bot_groups(banned)"),
    ("bot_groups", "idx_bot_groups_added_by", "bot_groups(added_by)"),
    ("bot_groups", "idx_bot_groups_log_channel",
     "bot_groups(log_channel_id)"),
    ("bot_groups", "idx_bot_groups_banned_cover",
     "bot_groups(banned) INCLUDE (chat_id, chat_name, username)"),
    # 🆕 v7.9.19 PERF-BOT-GROUPS-ADMIN: covering index لاستعلامات
    # "SELECT chat_id, chat_name, username, banned FROM bot_groups
    #  WHERE added_by = ?" (#9, #10 في /slow_queries — 5.3s لكل استعلام).
    # الفهرس الحالي idx_bot_groups_added_by يخدم WHERE لكنه يتطلب
    # Heap fetch لكل صف. هذا الـ covering index يتجنب الـ Heap fetch
    # تماماً (Index-Only Scan) → ~10x-50x أسرع.
    # INCLUDE(banned) يخدم SELECT banned أيضاً.
    ("bot_groups", "idx_bot_groups_added_by_cover",
     "bot_groups(added_by) INCLUDE (chat_id, chat_name, username, banned)"),

    # ─── user_groups_link (1) ───
    ("user_groups_link", "idx_user_groups_link_user_id",
     "user_groups_link(user_id)"),

    # ─── group_admins (1) ───
    ("group_admins", "idx_group_admins_user_chat",
     "group_admins(user_id, chat_id)"),

    # ─── hidden_owner_groups (1) ───
    ("hidden_owner_groups", "idx_hidden_owner_groups_owner_chat",
     "hidden_owner_groups(owner_id, chat_id)"),

    # ─── hidden_admins (1) ───
    ("hidden_admins", "idx_hidden_admins_admin_chat",
     "hidden_admins(admin_id, chat_id)"),

    # ─── anonymous_admins (2) ───
    ("anonymous_admins", "idx_anon_user_chat",
     "anonymous_admins(user_id, chat_id)"),
    ("anonymous_admins", "idx_anon_anon_chat",
     "anonymous_admins(anonymous_id, chat_id)"),

    # ─── banned_words (1) ───
    ("banned_words", "idx_banned_words_chat_word",
     "banned_words(chat_id, word)"),

    # ─── auto_replies (2) ───
    ("auto_replies", "idx_auto_replies_lookup",
     "auto_replies(chat_id, keyword, is_active)"),
    ("auto_replies", "idx_auto_replies_keyword_active",
     "auto_replies(keyword, is_active, chat_id)"),

    # ─── schedule (2) ───
    ("schedule", "idx_schedule_next_publish",
     "schedule(next_publish_date)"),
    ("schedule", "idx_schedule_channel_next",
     "schedule(channel_db_id, next_publish_date)"),

    # ─── subscriptions (2) ───
    ("subscriptions", "idx_sub_end", "subscriptions(end_date)"),
    ("subscriptions", "idx_subs_status_end_active",
     "subscriptions(status, end_date)"),
    ("subscriptions", "idx_subscriptions_user_status_end",
     "subscriptions(user_id, status, end_date)"),

    # ─── invoices (1) ───
    ("invoices", "idx_inv_user", "invoices(user_id)"),

    # ─── referrals (1) ───
    ("referrals", "idx_referrals_referrer_created",
     "referrals(referrer_id, created_at DESC)"),

    # ─── referral_rewards (1) ───
    ("referral_rewards", "idx_referral_rewards_count",
     "referral_rewards(referral_count)"),

    # ─── contests (1) ───
    ("contests", "idx_contests_status_end",
     "contests(status, end_date)"),

    # ─── contest_participants (1) ───
    ("contest_participants", "idx_contest_participants_contest",
     "contest_participants(contest_id)"),

    # ─── gift_codes (1) ───
    ("gift_codes", "idx_gift_codes_plan",
     "gift_codes(plan_id)"),

    # ─── user_penalties (3) ───
    ("user_penalties", "idx_penalties_user_chat_status_end",
     "user_penalties(user_id, chat_id, status, end_time)"),
    ("user_penalties", "idx_penalties_status_end",
     "user_penalties(status, end_time)"),
    ("user_penalties", "idx_penalties_active_id",
     "user_penalties(id) WHERE status = 'active' "
     "AND end_time IS NOT NULL"),

    # ─── user_points (1) ───
    ("user_points", "idx_user_points_value", "user_points(points DESC)"),

    # ─── support_tickets (1) ───
    ("support_tickets", "idx_tickets_status_created",
     "support_tickets(status, created_at DESC)"),

    # ─── payment_logs (1) ───
    ("payment_logs", "idx_payment_logs_user", "payment_logs(user_id)"),

    # ─── admin_logs (2) ───
    ("admin_logs", "idx_admin_logs_chat",
     "admin_logs(chat_id, id DESC)"),
    # 🆕 v7.9.16: idx_admin_logs_created — يخدم استعلامات التنظيف الدوري
    # `DELETE FROM admin_logs WHERE created_at < ?` (utils.py:4214)
    # التي كانت تعمل Seq Scan على الجدول كاملاً. كما يدعم
    # `WHERE chat_id = ? AND created_at >= ?` (utils.py:1602).
    ("admin_logs", "idx_admin_logs_created",
     "admin_logs(created_at)"),

    # ─── penalty_archive (1) ───
    ("penalty_archive", "idx_penalty_archive_archived",
     "penalty_archive(archived_at)"),

    # ─── sentiment_history (2) ───
    ("sentiment_history", "idx_sentiment_user_chat",
     "sentiment_history(user_id, chat_id)"),
    ("sentiment_history", "idx_sentiment_created",
     "sentiment_history(created_at)"),

    # ─── user_messages (1) ───
    ("user_messages", "idx_user_messages_chat",
     "user_messages(chat_id)"),

    # ─── scheduled_posts (1) ───
    ("scheduled_posts", "idx_scheduled_posts_time",
     "scheduled_posts(publish_time)"),

    # ─── user_reminder_settings (1) ───
    ("user_reminder_settings", "idx_reminder_subscription",
     "user_reminder_settings(subscription_reminder)"),

    # ─── user_violations (1) ───
    ("user_violations", "idx_user_violations_chat",
     "user_violations(chat_id)"),

    # ─── user_warnings (1) ───
    ("user_warnings", "idx_user_warnings_chat",
     "user_warnings(chat_id)"),

    # ─── bot_addition_log (1) ───
    ("bot_addition_log", "idx_bot_addition_log_chat",
     "bot_addition_log(chat_id, added_at DESC)"),

    # ─── auto_blocked_sources (2) ───
    ("auto_blocked_sources", "idx_auto_blocked_hit_count",
     "auto_blocked_sources(hit_count DESC)"),
    ("auto_blocked_sources", "idx_auto_blocked_last_seen",
     "auto_blocked_sources(last_seen DESC)"),

    ("auto_reply_settings", "idx_auto_reply_settings_chat",
     "auto_reply_settings(chat_id)"),

    # ─── group_security (2) ───
    # 🆕 v7.9.16: idx_group_security_chat أُعيد كـ PRIMARY لأن كل
    # استعلامات group_security تستخدم WHERE chat_id = $1. حذفه الخاطئ
    # إلى DEPRECATED_INDEXES تسبب 8/10 من أبطأ الاستعلامات في /audit_full.
    ("group_security", "idx_group_security_chat",
     "group_security(chat_id)"),
    ("group_security", "idx_group_security_postbot",
     "group_security(delete_postbot_pattern) "
     "WHERE delete_postbot_pattern = 1"),

    # ─── mv_active_user_limits (1) ───
    ("mv_active_user_limits", "idx_mv_active_user_limits_user_id",
     "mv_active_user_limits(user_id)"),
]

# 🆕 v7.9.15: 22 فهرس مُهمَل إضافي (idx_ar_usage + 21 مكرر/prefix)
DEPRECATED_INDEXES = [
    # ─── posts قديمة ───
    "idx_posts_channel",
    "idx_posts_published",
    "idx_posts_channel_published",
    "idx_posts_channel_pub_fail_created_optimized",
    "idx_posts_next", "idx_posts_channel_unpub",
    "idx_posts_channel_pub", "idx_posts_channel_pub_fail",
    "idx_posts_channel_pub_fail_count",
    "idx_posts_fail", "idx_posts_created_at",
    "idx_posts_fail_count", "idx_posts_channel_created",
    "idx_posts_channel_fail",

    # ─── subscriptions قديمة ───
    "idx_sub_user_status_end", "idx_subscriptions_active",
    "idx_subscriptions_active_end",

    # ─── user_channels قديمة ───
    "idx_user_channels_user_banned_only",
    "idx_user_channels_user_banned_id",
    "idx_user_channels_id_user", "idx_uc_user_banned",
    "idx_uc_channel_id", "idx_uc_active",
    # 🆕 v7.9.16: أُضيف idx_user_channels_user_id_only — كان subset
    # زائداً من idx_user_channels_user_banned و idx_user_channels_user_created.
    "idx_user_channels_user_id_only",

    # ─── user_penalties قديمة ───
    "idx_penalties_user_chat_status", "idx_penalties_user_chat",
    "idx_user_penalties_active_end", "idx_user_penalties_expiry",
    "idx_user_penalties_cleanup", "idx_penalties_chat_status",
    "idx_penalties_expiry",
    "idx_penalties_cleanup",
    "idx_penalties_end_time",
    # 🆕 v7.9.16: أُزيل idx_security_chat و idx_group_security_chat من
    # DEPRECATED_INDEXES — هذان الفهرسان حيويان لاستعلامات
    # `WHERE chat_id = $1` على group_security (الاستعلامات الأبطأ في
    # /audit_full). حذفهما الخاطئ كان سبب بطء 8/10 من الاستعلامات الأعلى.

    # ─── others قديمة ───
    "idx_banned_words_word",
    "idx_reminders_subscription", "idx_reminders_user",
    "idx_admin_logs_created", "idx_admin_logs_admin",
    "idx_anonymous_admins_chat", "idx_anonymous_admins_user",
    "idx_hidden_admin_admin",
    "idx_group_admins_user", "idx_group_admins_chat",
    "idx_sched_next", "idx_schedule_next", "idx_schedule_next_channel",
    "idx_contest_participants_user",
    "idx_users_updated", "idx_users_trial_used",
    "idx_users_subscription", "idx_users_referral",
    "idx_users_banned_publish",
    "idx_referrals_referred", "idx_referrals_created",
    "idx_contests_end",
    "idx_hidden_owner_owner",
    "idx_tickets_user", "idx_tickets_number",
    "idx_inv_status", "idx_inv_number",
    "idx_auto_replies_keyword", "idx_ar_keyword",
    "idx_settings_key",
    "idx_user_violations_user",
    "idx_violations_user_chat",
    "idx_user_warnings_user",
    "idx_ugl_user",

    # 🆕 v7.9.15: idx_ar_usage — الأهم (2.31s → <30ms)
    "idx_ar_usage",

    # 🆕 v7.9.15: 21 فهرس مكرر/prefix
    "idx_uc_user",
    "idx_group_admins_user_id",
    "idx_hidden_owner_groups_owner_id",
    "idx_hidden_admins_admin_id",
    "idx_anonymous_admins_user_id",
    "idx_anonymous_admins_anonymous_id",
    "idx_banned_words_chat",
    "idx_ar_chat",
    "idx_ar_chat_keyword",
    "idx_auto_replies_active_keyword",
    "idx_sub_user",
    "idx_sub_status",
    "idx_subscriptions_user_status",
    "idx_referrals_referrer",
    "idx_contests_status",
    "idx_penalties_user",
    "idx_penalties_chat",
    "idx_penalties_status",
    "idx_points_user",
    "idx_tickets_status",
    "idx_schedule_channel_db_id",
]

CRITICAL_INDEX_NAMES = frozenset({
    "idx_bot_groups_log_channel",
    "idx_bot_groups_added_by",
    "idx_posts_channel_pub_fail_created",
    "idx_posts_channel_pub_at",
    "idx_posts_channel_unpub_fresh_created",
    "idx_penalties_user_chat_status_end",
    "idx_penalties_status_end",
    "idx_penalties_active_id",
    "idx_user_channels_user_banned",
    "idx_subscriptions_user_status_end",
    "idx_schedule_channel_next",
    "idx_banned_words_chat_word",
    "idx_auto_replies_keyword_active",
    "idx_user_violations_chat",
    "idx_user_warnings_chat",
    "idx_bot_groups_banned_cover",
    "idx_bot_addition_log_chat",
    "idx_user_channels_removed_at",
    # 🆕 v7.9.17: فهارس جزئية لـ WHERE removed_at IS NULL — حيوية
    # لكل استعلامات "القنوات النشطة" (الأغلبية الساحقة).
    "idx_user_channels_user_active_created",
    "idx_user_channels_user_banned_active",
    "idx_group_security_postbot",
    # 🆕 v7.9.16: idx_group_security_chat — حيوي لاستعلامات
    # WHERE chat_id = $1 على group_security (أبطأ الاستعلامات في /audit_full).
    "idx_group_security_chat",
    "idx_mv_active_user_limits_user_id",
    "idx_posts_channel_published_created",
    # 🆕 v7.9.16: idx_admin_logs_created — يخدم تنظيف admin_logs الدوري
    # (DELETE WHERE created_at < ?) الذي كان Seq Scan.
    "idx_admin_logs_created",
    # 🆕 v7.9.16: حُذف idx_user_channels_user_id_only — subset زائد
    # (نُقل إلى DEPRECATED_INDEXES). الفهرس الأطول يغطيه.
    "idx_auto_replies_lookup",
    # 🆕 v7.9.19: covering index لاستعلامات bot_groups WHERE added_by=?
    # (#9, #10 في /slow_queries — 5.3s). Index-Only Scan بدل Heap fetch.
    "idx_bot_groups_added_by_cover",
    # 🆕 v7.9.19: فهرس جزئي لـ CTE post_counts (#3 في /slow_queries — 7.1s).
    # WHERE published IN (0,1) → Aggregate أصغر بكثير.
    "idx_posts_counts_partial",
})

# ═══════════════════════════════════════════════════════════════════════
# دوال مساعدة
# ═══════════════════════════════════════════════════════════════════════

def _is_valid_index_name(name: str) -> bool:
    if not name or not isinstance(name, str):
        return False
    return bool(re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", name))


def _is_valid_column_def(defn: str) -> bool:
    """تحقق أن تعريف عمود (نوع + DEFAULT) آمن — يمنع حقن SQL عبر col_def."""
    if not defn or not isinstance(defn, str):
        return False
    # يسمح فقط: أحرف، أرقام، مسافات، أقواس، اقتباس مفرد، فاصلة، نقطة،
    # شرطة، يساوي — يكفي لكل أنواع الأعمدة في *_NEW_COLUMNS.
    return bool(re.match(r"^[A-Za-z0-9_ \-()'\".,=]+$", defn))


def _safe_add_column_sql(table: str, col_name: str, col_def: str) -> str:
    """يبني عبارة ALTER TABLE ... ADD COLUMN بعد التحقق من المُعرّفات.

    يرفع ValueError إذا كان table أو col_name غير صالحين، أو col_def
    يحتوي أحرفاً غير آمنة. الاستدعاءات تستخدم table/col_name من ثوابت
    ثابتة، لكن هذا التحقق يحمي ضد أي تعديل مستقبلي للثوابت.
    """
    if not _is_valid_index_name(table):
        raise ValueError(f"unsafe table name in ADD COLUMN: {table!r}")
    if not _is_valid_index_name(col_name):
        raise ValueError(f"unsafe column name in ADD COLUMN: {col_name!r}")
    if not _is_valid_column_def(col_def):
        raise ValueError(f"unsafe column def in ADD COLUMN: {col_def!r}")
    return "ALTER TABLE " + table + " ADD COLUMN " + col_name + " " + col_def


def _is_advanced_index(cols: str) -> bool:
    if not cols:
        return False
    s = cols.upper()
    return " WHERE " in s or " INCLUDE " in s


MYSQL_SKIP_INDEXES = frozenset(
    n for _, n, c in COMMON_INDEXES if _is_advanced_index(c)
)

_STRICT_INDEX_CHECK = os.getenv("DB_STRICT_INDEX_CHECK", "0") == "1"

if _STRICT_INDEX_CHECK:
    if len(COMMON_INDEXES) != EXPECTED_INDEX_COUNT:
        raise RuntimeError(
            f"❌ عدد الفهارس غير مطابق: "
            f"متوقع {EXPECTED_INDEX_COUNT}، وُجد {len(COMMON_INDEXES)}."
        )

_index_names = [n for _, n, _ in COMMON_INDEXES]
_duplicates = [n for n in set(_index_names) if _index_names.count(n) > 1]
if _duplicates:
    raise RuntimeError(
        f"❌ أسماء فهارس مكررة في COMMON_INDEXES: {_duplicates}"
    )


def _safe_now_iso(TimeUtils) -> str:
    if TimeUtils:
        try:
            return TimeUtils.sql_iso()
        except Exception as e:
            logging.debug(f"_safe_now_iso fallback: {e}")
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _safe_now_dt(TimeUtils):
    if TimeUtils:
        try:
            return TimeUtils.utc_now()
        except Exception as e:
            logging.debug(f"_safe_now_dt fallback: {e}")
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _now_utc_iso_aware() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _get_pg_version_cached(conn, logger=None) -> int:
    key = id(conn)
    cached = _PG_VERSION_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        raw = await conn.fetchval("SHOW server_version_num")
        ver = int(raw) // 10000 if raw else 0
    except Exception as e:
        if logger:
            logger.debug(f"_get_pg_version_cached: {e}")
        ver = 0
    _PG_VERSION_CACHE[key] = ver
    if len(_PG_VERSION_CACHE) > 64:
        _PG_VERSION_CACHE.clear()
        _PG_VERSION_CACHE[key] = ver
    return ver


# ═══════════════════════════════════════════════════════════════════════
# فترة تهدئة الإقلاع
# ═══════════════════════════════════════════════════════════════════════

async def _should_run_startup_maintenance(
    conn, db_type: str, logger=None,
) -> bool:
    try:
        if db_type == "postgres":
            val = await conn.fetchval(
                "SELECT value FROM settings "
                "WHERE key = 'last_startup_checks_at'"
            )
        elif db_type == "sqlite":
            cursor = await conn.execute(
                "SELECT value FROM settings "
                "WHERE key = 'last_startup_checks_at'"
            )
            try:
                row = await cursor.fetchone()
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
            val = row[0] if row else None
        else:
            cursor = await conn.cursor()
            try:
                await cursor.execute(
                    "SELECT `value` FROM settings "
                    "WHERE `key` = 'last_startup_checks_at'"
                )
                row = await cursor.fetchone()
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
            val = row[0] if row else None

        if not val:
            return True

        last_dt = datetime.fromisoformat(str(val))
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - last_dt).total_seconds()
        return age >= STARTUP_MAINTENANCE_COOLDOWN_SECONDS

    except Exception as e:
        if logger:
            logger.debug(f"_should_run_startup_maintenance: {e}")
        return True


async def _mark_startup_maintenance_done(
    conn, db_type: str, logger=None,
) -> None:
    now_iso = _now_utc_iso_aware()
    try:
        if db_type == "postgres":
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES ($1, $2) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                "last_startup_checks_at", now_iso,
            )
        elif db_type == "sqlite":
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                ("last_startup_checks_at", now_iso),
            )
            try:
                await conn.commit()
            except Exception:
                pass
        else:
            cursor = await conn.cursor()
            try:
                await cursor.execute(
                    "INSERT INTO settings (`key`, `value`) "
                    "VALUES (%s, %s) "
                    "ON DUPLICATE KEY UPDATE `value` = VALUES(`value`)",
                    ("last_startup_checks_at", now_iso),
                )
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
            try:
                await conn.commit()
            except Exception:
                pass
    except Exception as e:
        if logger:
            logger.debug(f"_mark_startup_maintenance_done: {e}")


# ═══════════════════════════════════════════════════════════════════════
# أدوات معالجة النصوص
# ═══════════════════════════════════════════════════════════════════════

def _normalize_columns(col_str: str) -> str:
    if not col_str:
        return ""
    s = col_str.replace(" ", "").lower()
    s = s.replace("public.", "")
    return s


def _normalize_columns_mysql(col_str: str) -> str:
    if not col_str:
        return ""
    s = col_str.lower()
    s = re.sub(r"\s+(asc|desc)\b", "", s)
    s = s.replace(" ", "")
    return s


def _parse_expected_columns(cols: str) -> str:
    if not cols:
        return ""
    m = re.match(r"^\w+\s*\((.+?)\)(?:\s|$)", cols.strip())
    if not m:
        return ""
    return m.group(1)


def _adapt_cols_for_db(cols: str, db_type: str) -> str:
    if not cols:
        return cols
    if db_type == "postgres":
        return cols

    s = cols

    include_match = re.search(
        r"\s+INCLUDE\s*\([^)]*\)", s, re.IGNORECASE
    )
    if include_match:
        s = (s[:include_match.start()] + s[include_match.end():]).rstrip()

    if db_type == "mysql":
        s = re.sub(
            r"\s+WHERE\s+.*$", "", s,
            flags=re.IGNORECASE | re.DOTALL,
        )
        s = s.rstrip()

    return s


def _get_expected_cols_for_index(
    idx_name: str, db_type: str = "postgres"
) -> str:
    for _table, name, cols in COMMON_INDEXES:
        if name == idx_name:
            return _adapt_cols_for_db(cols, db_type)
    return ""


# =====================================================================
# أدوات CONCURRENTLY للفهارس
# =====================================================================

async def _get_table_row_count_postgres(conn, table_name: str) -> int:
    if not _is_valid_index_name(table_name):
        return 0
    try:
        count = await conn.fetchval("""
            SELECT COALESCE(s.n_live_tup, 0)
            FROM pg_stat_all_tables s
            JOIN pg_class c ON c.oid = s.relid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relname = $1
              AND n.nspname = current_schema()
        """, table_name)
        if count and int(count) > 0:
            return int(count)

        reltuples = await conn.fetchval("""
            SELECT c.reltuples::bigint
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relname = $1
              AND n.nspname = current_schema()
              AND c.relkind IN ('r', 'm')
        """, table_name)
        est = max(int(reltuples or 0), 0)
        if est > 0:
            return est

        actual = await conn.fetchval(f"""
            SELECT COUNT(*) FROM (
                SELECT 1 FROM {table_name} LIMIT $1
            ) sub
        """, CONCURRENT_INDEX_MIN_ROWS + 1)
        return int(actual or 0)
    except Exception:
        return 0


async def _safe_drop_index_postgres(
    conn, logger, idx_name: str,
    force_non_concurrent: bool = False,
) -> bool:
    if not _is_valid_index_name(idx_name):
        return False

    if force_non_concurrent:
        try:
            await conn.execute(f"DROP INDEX IF EXISTS {idx_name}")
            return True
        except Exception as e:
            if logger:
                logger.debug(
                    f"⚠️ فشل حذف {idx_name} (non-concurrent): {e}"
                )
            return False

    try:
        await conn.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {idx_name}")
        return True
    except Exception as e:
        err = str(e).lower()
        if "cannot run inside a transaction" in err:
            try:
                await conn.execute(f"DROP INDEX IF EXISTS {idx_name}")
                return True
            except Exception as e2:
                if logger:
                    logger.debug(
                        f"⚠️ فشل حذف {idx_name} (fallback): {e2}"
                    )
                return False
        if logger:
            logger.debug(f"⚠️ فشل حذف {idx_name}: {e}")
        return False


async def _drop_invalid_indexes_postgres(
    conn, logger,
    force_non_concurrent: bool = False,
) -> int:
    try:
        rows = await conn.fetch("""
            SELECT c.relname AS index_name
            FROM pg_index i
            JOIN pg_class c ON c.oid = i.indexrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE NOT i.indisvalid
              AND n.nspname = current_schema()
              AND c.relname = ANY($1::text[])
        """, [n for _, n, _ in COMMON_INDEXES])

        if not rows:
            return 0

        if logger:
            logger.warning(
                f"🧹 PG: وُجد {len(rows)} فهرس INVALID — بدء التنظيف"
            )

        dropped = 0
        for r in rows:
            idx = r["index_name"]
            if await _safe_drop_index_postgres(
                conn, logger, idx,
                force_non_concurrent=force_non_concurrent,
            ):
                dropped += 1
                if logger:
                    logger.info(f"🧹 PG: حُذف فهرس INVALID {idx}")

        return dropped
    except Exception as e:
        if logger:
            logger.debug(f"_drop_invalid_indexes_postgres: {e}")
        return 0


async def _create_index_postgres_smart(
    conn, logger, idx_name: str, cols: str,
    table_row_cache=None,
    force_non_concurrent: bool = False,
) -> str:
    if not _is_valid_index_name(idx_name):
        return "failed"

    table_match = re.match(r"^(\w+)\s*\(", cols.strip())
    if not table_match:
        return "failed"
    table_name = table_match.group(1)

    use_concurrently = False
    row_count = 0
    if not force_non_concurrent and CONCURRENT_INDEX_MIN_ROWS > 0:
        if table_row_cache is not None and table_name in table_row_cache:
            row_count = table_row_cache[table_name]
        else:
            row_count = await _get_table_row_count_postgres(conn, table_name)
            if table_row_cache is not None:
                table_row_cache[table_name] = row_count
        if row_count >= CONCURRENT_INDEX_MIN_ROWS:
            use_concurrently = True
    elif force_non_concurrent and CONCURRENT_INDEX_MIN_ROWS > 0:
        if table_row_cache is not None and table_name in table_row_cache:
            row_count = table_row_cache[table_name]
        else:
            row_count = await _get_table_row_count_postgres(conn, table_name)
            if table_row_cache is not None:
                table_row_cache[table_name] = row_count
        if row_count >= CONCURRENT_INDEX_MIN_ROWS * 5:
            if logger:
                logger.warning(
                    f"⚠️ PG: {idx_name} — non-concurrent على جدول كبير "
                    f"({row_count} صف) داخل tx → احتمال قفل طويل"
                )

    if use_concurrently:
        stmt = f"CREATE INDEX CONCURRENTLY {idx_name} ON {cols}"
    else:
        stmt = f"CREATE INDEX IF NOT EXISTS {idx_name} ON {cols}"

    try:
        await conn.execute(stmt)
        if use_concurrently and logger:
            logger.info(
                f"✅ PG: أُنشئ {idx_name} بـ CONCURRENTLY "
                f"(جدول {table_name} ≥ {CONCURRENT_INDEX_MIN_ROWS} صف)"
            )
        return "created_cc" if use_concurrently else "created"
    except Exception as e:
        err = str(e).lower()

        if "already exists" in err or "duplicate" in err:
            return "duplicate"

        if use_concurrently and "cannot run inside a transaction" in err:
            if logger:
                logger.debug(
                    f"⚠️ PG: {idx_name} — CONCURRENTLY داخل tx، تراجع"
                )
            try:
                await conn.execute(
                    f"CREATE INDEX IF NOT EXISTS {idx_name} ON {cols}"
                )
                return "created"
            except Exception as e2:
                err2 = str(e2).lower()
                if "already exists" in err2 or "duplicate" in err2:
                    return "duplicate"
                if logger:
                    logger.warning(
                        f"⚠️ PG: فشل الفهرس {idx_name} (fallback): {e2}"
                    )
                return "failed"

        if use_concurrently and (
            "concurrently" in err and "not supported" in err
        ):
            if logger:
                logger.debug(
                    f"⚠️ PG: {idx_name} — CONCURRENTLY غير مدعوم، تراجع"
                )
            try:
                await conn.execute(
                    f"CREATE INDEX IF NOT EXISTS {idx_name} ON {cols}"
                )
                return "created"
            except Exception as e2:
                err2 = str(e2).lower()
                if "already exists" in err2 or "duplicate" in err2:
                    return "duplicate"
                if logger:
                    logger.warning(
                        f"⚠️ PG: فشل الفهرس {idx_name}: {e2}"
                    )
                return "failed"

        if logger:
            logger.warning(f"⚠️ PG: فشل الفهرس {idx_name}: {e}")
        return "failed"


# ═══════════════════════════════════════════════════════════════════════
# 🆕 v7.9.15 FIX-BROKEN-HYPERTABLES
# 🆕 v7.9.16 FIX-HYPERTABLE-SERIAL-RESTORE
# ═══════════════════════════════════════════════════════════════════════
# تحويل hypertables المشوّهة إلى جداول عادية.

async def _dehypertable_one_postgres(
    conn, logger, table: str,
) -> bool:
    """تحويل hypertable واحد إلى جدول عادي مع الحفاظ على البيانات.

    🆕 v7.9.16: بعد التحويل، نتحقق من أن عمود id يملك DEFAULT صالحاً
    (sequence حي)، وإلا ننشئ واحداً جديداً ونزامنه مع MAX(id).
    هذا يمنع NotNullViolationError على admin_logs.id وغيرها.
    """
    if not _is_valid_index_name(table):
        return False

    tmp = f"_dehypertable_{table}_tmp"

    try:
        try:
            is_ht = await conn.fetchval(
                "SELECT 1 FROM timescaledb_information.hypertables "
                "WHERE hypertable_schema = current_schema() "
                "  AND hypertable_name = $1",
                table,
            )
        except Exception:
            return False

        if not is_ht:
            return True

        # فك ضغط chunks (إن كانت مضغوطة)
        try:
            await conn.execute(
                "SELECT decompress_chunk(c, true) "
                "FROM show_chunks('{}') c".format(_validate_col(table))
            )
        except Exception as _de:
            if logger:
                logger.debug(f"decompress {table}: {_de}")

        # نسخ ونقل داخل transaction واحد
        async with conn.transaction():
            await conn.execute("DROP TABLE IF EXISTS {}".format(_validate_col(tmp)))
            await conn.execute(
                "CREATE TABLE {} (LIKE {} INCLUDING ALL)".format(_validate_col(tmp), _validate_col(table))
            )
            await conn.execute(
                "INSERT INTO {} SELECT * FROM {}".format(_validate_col(tmp), _validate_col(table))
            )

            orig = await conn.fetchval(
                "SELECT COUNT(*) FROM {}".format(_validate_col(table))
            )
            new = await conn.fetchval(
                "SELECT COUNT(*) FROM {}".format(_validate_col(tmp))
            )

            if int(orig or 0) != int(new or 0):
                raise RuntimeError(
                    f"row count mismatch: orig={orig}, new={new}"
                )

            await conn.execute("DROP TABLE {} CASCADE".format(_validate_col(table)))
            await conn.execute(
                "ALTER TABLE {} RENAME TO {}".format(_validate_col(tmp), _validate_col(table))
            )

        # ════════════════════════════════════════════════════════════════
        # 🆕 v7.9.16 FIX-HYPERTABLE-SERIAL-RESTORE
        # بعد DROP TABLE CASCADE، التسلسل القديم (OWNED BY admin_logs.id)
        # قد يكون قُتل. هذا الفحص يعيد إنشاء sequence جديد إن لزم.
        # ════════════════════════════════════════════════════════════════
        try:
            default_expr = await conn.fetchval(
                "SELECT column_default "
                "FROM information_schema.columns "
                "WHERE table_name = $1 "
                "  AND column_name = 'id' "
                "  AND table_schema = current_schema()",
                table,
            )

            has_valid_default = False
            if default_expr and "nextval(" in str(default_expr).lower():
                # استخراج اسم التسلسل والتحقق من أنه حي
                m = re.search(r"nextval\('([^']+)'", str(default_expr))
                if m:
                    seq_ref = m.group(1).split(".")[-1].strip('"')
                    seq_exists = await conn.fetchval(
                        "SELECT 1 FROM pg_class "
                        "WHERE relname = $1 AND relkind = 'S'",
                        seq_ref,
                    )
                    has_valid_default = seq_exists is not None

            if not has_valid_default:
                seq_name = f"{table}_id_seq"
                await conn.execute(
                    f"CREATE SEQUENCE IF NOT EXISTS {seq_name}"
                )
                await conn.execute(
                    f"ALTER SEQUENCE {seq_name} "
                    f"OWNED BY {table}.id"
                )
                await conn.execute(
                    "ALTER TABLE {} "
                    "ALTER COLUMN id SET DEFAULT "
                    "nextval('{}')".format(_validate_col(table), _validate_col(seq_name))
                )
                await conn.execute(
                    "SELECT setval('{}', "
                    "COALESCE((SELECT MAX(id) FROM {}), 0) + 1, "
                    f"false)".format(_validate_col(seq_name), _validate_col(table))
                )
                if logger:
                    logger.warning(
                        f"✅ v7.9.16 RESTORED SERIAL on {table}.id "
                        f"(sequence={seq_name})"
                    )
        except Exception as _sr_e:
            if logger:
                logger.error(
                    f"⚠️ v7.9.16: فشل استعادة SERIAL على {table}.id: "
                    f"{_sr_e} — v7.7.75 SERIAL-AUDIT سيتولى "
                    f"الإصلاح في الإقلاع التالي"
                )

        if logger:
            logger.warning(
                f"✅ DEHYPERTABLE {table}: {orig} صف migrated "
                f"(hypertable → regular table)"
            )
        return True

    except Exception as e:
        if logger:
            logger.error(f"❌ DEHYPERTABLE {table}: {e}")
        try:
            await conn.execute("DROP TABLE IF EXISTS {}".format(_validate_col(tmp)))
        except Exception:
            pass
        return False


async def _dehypertable_if_needed_postgres(conn, logger) -> int:
    """فحص وإصلاح الجداول المشوّهة — مرة واحدة فقط لكل قاعدة بيانات."""
    try:
        has_ts = await conn.fetchval(
            "SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'"
        )
        if not has_ts:
            return 0
    except Exception:
        return 0

    try:
        done = await conn.fetchval(
            "SELECT value FROM settings WHERE key = $1",
            _DEHYPERTABLE_FLAG_KEY,
        )
        if done == "done":
            return 0
    except Exception:
        pass

    try:
        rows = await conn.fetch(
            "SELECT hypertable_name "
            "FROM timescaledb_information.hypertables "
            "WHERE hypertable_schema = current_schema() "
            "  AND hypertable_name = ANY($1::text[])",
            list(_DEHYPERTABLE_TARGETS),
        )
        actual = [r["hypertable_name"] for r in rows]
    except Exception:
        return 0

    if not actual:
        try:
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES ($1, $2) "
                "ON CONFLICT (key) DO UPDATE "
                "SET value = EXCLUDED.value",
                _DEHYPERTABLE_FLAG_KEY, "done",
            )
        except Exception:
            pass
        return 0

    if logger:
        logger.warning(
            f"🚨 DEHYPERTABLE-START: {len(actual)} جدول مشوّه "
            f"({actual}) — بدء التحويل لجدول عادي..."
        )

    fixed = 0
    for table in actual:
        try:
            ok = await _dehypertable_one_postgres(conn, logger, table)
            if ok:
                fixed += 1
        except Exception as e:
            if logger:
                logger.error(f"dehypertable {table} failed: {e}")

    if fixed == len(actual):
        try:
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES ($1, $2) "
                "ON CONFLICT (key) DO UPDATE "
                "SET value = EXCLUDED.value",
                _DEHYPERTABLE_FLAG_KEY, "done",
            )
        except Exception:
            pass
        if logger:
            logger.warning(
                f"✅ DEHYPERTABLE-DONE: {fixed}/{len(actual)} جدول "
                f"تم تحويلها بنجاح — لن يُعاد الفحص أبداً"
            )
    else:
        if logger:
            logger.error(
                f"⚠️ DEHYPERTABLE-PARTIAL: {fixed}/{len(actual)} نجحت "
                f"— سيُعاد المحاولة في الإقلاع التالي"
            )

    return fixed


# ═══════════════════════════════════════════════════════════════════════
# ضمان الفهارس الحرجة على الجداول الصغيرة
# ═══════════════════════════════════════════════════════════════════════

async def _ensure_critical_small_indexes_postgres(conn, logger) -> int:
    try:
        created = 0
        skipped = 0
        failed = 0

        for table, idx_name, stmt in CRITICAL_SMALL_TABLE_INDEXES:
            if not _is_valid_index_name(table):
                continue
            if not _is_valid_index_name(idx_name):
                continue

            try:
                exists = await conn.fetchval(
                    "SELECT 1 FROM pg_indexes "
                    "WHERE indexname = $1 "
                    "  AND schemaname = ANY(current_schemas(false)) "
                    "  AND tablename = $2 LIMIT 1",
                    idx_name, table,
                )
                if exists:
                    skipped += 1
                    continue

                await conn.execute(stmt)
                created += 1
                if logger:
                    logger.info(
                        f"⚡ FIX-C12b: أُنشئ فهرس حرج {idx_name} "
                        f"على {table}"
                    )
            except Exception as e:
                failed += 1
                if logger:
                    logger.warning(
                        f"⚠️ FIX-C12b: فشل فهرس {idx_name} على "
                        f"{table}: {e}"
                    )

        if logger and (created or failed):
            logger.info(
                f"⚡ FIX-C12b: critical small indexes → "
                f"created={created} skipped={skipped} failed={failed}"
            )
        return created
    except Exception as e:
        if logger:
            logger.warning(
                f"⚠️ _ensure_critical_small_indexes_postgres: {e}"
            )
        return 0


# ═══════════════════════════════════════════════════════════════════════
# PERF-3: دمج فحوصات الفهارس
# ═══════════════════════════════════════════════════════════════════════

async def _run_combined_index_checks_postgres(
    conn, logger,
    in_transaction: bool = False,
) -> None:
    try:
        _force_nc = bool(in_transaction)
        if _force_nc and logger:
            logger.debug(
                "⚙️ FIX-C10: CONCURRENTLY معطّل (داخل transaction)"
            )

        try:
            await _ensure_critical_small_indexes_postgres(conn, logger)
        except Exception as _c12_e:
            if logger:
                logger.debug(f"FIX-C12b pre-step: {_c12_e}")

        await _drop_invalid_indexes_postgres(
            conn, logger,
            force_non_concurrent=_force_nc,
        )

        all_names = [n for _, n, _ in COMMON_INDEXES]
        rows = await conn.fetch(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE indexname = ANY($1::text[]) "
            "  AND schemaname = ANY(current_schemas(false))",
            all_names,
        )
        existing_defs = {r["indexname"]: (r["indexdef"] or "") for r in rows}
        existing_names = set(existing_defs.keys())

        missing_critical = CRITICAL_INDEX_NAMES - existing_names
        if missing_critical and logger:
            logger.warning(
                f"⚠️ PG: {len(missing_critical)} فهرس حرج مفقود: "
                f"{sorted(missing_critical)[:5]}..."
            )

        to_create: list = []
        to_drop_def_mismatch: list = []

        for _table, idx_name, cols in COMMON_INDEXES:
            if not _is_valid_index_name(idx_name):
                continue

            if idx_name not in existing_names:
                to_create.append((idx_name, cols))
                continue

            if _is_advanced_index(cols):
                continue

            actual_def = existing_defs.get(idx_name, "")
            m = re.search(
                r"USING\s+\w+\s+\(([^)]+)\)",
                actual_def, re.IGNORECASE,
            )
            if not m:
                continue

            actual_cols = _normalize_columns(m.group(1))
            expected_cols = _normalize_columns(
                _parse_expected_columns(cols)
            )
            if actual_cols != expected_cols:
                to_drop_def_mismatch.append((idx_name, cols))

        dropped = 0
        for idx_name, _cols in to_drop_def_mismatch:
            if await _safe_drop_index_postgres(
                conn, logger, idx_name,
                force_non_concurrent=_force_nc,
            ):
                dropped += 1

        created = 0
        created_cc = 0
        row_cache: dict = {}

        all_to_create = to_create + [
            (n, c) for n, c in to_drop_def_mismatch
        ]
        for idx_name, cols in all_to_create:
            cols_adapted = _adapt_cols_for_db(cols, "postgres")
            if not cols_adapted:
                continue
            result = await _create_index_postgres_smart(
                conn, logger, idx_name, cols_adapted, row_cache,
                force_non_concurrent=_force_nc,
            )
            if result in ("created", "created_cc"):
                created += 1
                if result == "created_cc":
                    created_cc += 1

        dropped_dep = 0
        try:
            dep_rows = await conn.fetch(
                "SELECT indexname FROM pg_indexes "
                "WHERE indexname = ANY($1::text[]) "
                "  AND schemaname = ANY(current_schemas(false))",
                list(DEPRECATED_INDEXES),
            )
            for r in dep_rows:
                dep_name = r["indexname"]
                if await _safe_drop_index_postgres(
                    conn, logger, dep_name,
                    force_non_concurrent=_force_nc,
                ):
                    dropped_dep += 1
        except Exception as _e:
            if logger:
                logger.debug(f"drop deprecated: {_e}")

        if logger and (created or dropped or dropped_dep):
            logger.info(
                f"✅ PG combined-index-check: "
                f"أُنشئ={created} (CONCURRENTLY={created_cc})، "
                f"تعريف خاطئ={dropped}، قديم={dropped_dep}"
            )
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ _run_combined_index_checks_postgres: {e}")


# =====================================================================
# Auto-blocked sources
# =====================================================================

async def _ensure_auto_blocked_table_postgres(conn, logger):
    try:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS auto_blocked_sources (
                source_id BIGINT PRIMARY KEY,
                source_type VARCHAR(20) DEFAULT 'channel',
                source_name VARCHAR(255) DEFAULT '',
                first_seen TIMESTAMP DEFAULT NOW(),
                last_seen TIMESTAMP DEFAULT NOW(),
                hit_count INTEGER DEFAULT 1,
                reason VARCHAR(100) DEFAULT 'auto_detected',
                auto_added BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)
        return True
    except Exception as e:
        if logger:
            logger.debug(f"ensure auto_blocked_sources (PG): {e}")
        return False


async def _ensure_auto_blocked_table_sqlite(conn, logger):
    try:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS auto_blocked_sources (
                source_id INTEGER PRIMARY KEY,
                source_type TEXT DEFAULT 'channel',
                source_name TEXT DEFAULT '',
                first_seen TEXT,
                last_seen TEXT,
                hit_count INTEGER DEFAULT 1,
                reason TEXT DEFAULT 'auto_detected',
                auto_added INTEGER DEFAULT 1,
                created_at TEXT
            )
        """)
        try:
            await conn.commit()
        except Exception:
            pass
        return True
    except Exception as e:
        if logger:
            logger.debug(f"ensure auto_blocked_sources (SQLite): {e}")
        return False


async def _ensure_auto_blocked_table_mysql(conn, logger):
    try:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS auto_blocked_sources (
                source_id BIGINT PRIMARY KEY,
                source_type VARCHAR(20) DEFAULT 'channel',
                source_name VARCHAR(255) DEFAULT '',
                first_seen DATETIME DEFAULT CURRENT_TIMESTAMP,
                last_seen DATETIME DEFAULT CURRENT_TIMESTAMP,
                hit_count INT DEFAULT 1,
                reason VARCHAR(100) DEFAULT 'auto_detected',
                auto_added TINYINT(1) DEFAULT 1,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        try:
            await conn.commit()
        except Exception:
            pass
        return True
    except Exception as e:
        if logger:
            logger.debug(f"ensure auto_blocked_sources (MySQL): {e}")
        return False


# =====================================================================
# تنظيف admin_logs
# =====================================================================

async def _cleanup_old_admin_logs_postgres(conn, logger):
    total_deleted = 0

    try:
        deleted = await conn.fetchval(
            "WITH d AS ("
            "  DELETE FROM admin_logs "
            "  WHERE created_at < NOW() - "
            f"  INTERVAL '{ADMIN_LOGS_RETENTION_DAYS} days' "
            "  RETURNING 1"
            ") SELECT COUNT(*) FROM d"
        )
        deleted = int(deleted or 0)
        if deleted:
            total_deleted += deleted
            if logger:
                logger.info(
                    f"🧹 PG: حُذف {deleted} صف قديم من admin_logs "
                    f"(> {ADMIN_LOGS_RETENTION_DAYS} يوم)"
                )
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ PG cleanup admin_logs (age): {e}")

    try:
        total = await conn.fetchval("SELECT COUNT(*) FROM admin_logs")
        if total and total > ADMIN_LOGS_MAX_ROWS:
            to_delete = total - ADMIN_LOGS_MAX_ROWS
            deleted = await conn.fetchval(
                "WITH d AS ("
                "  DELETE FROM admin_logs "
                "  WHERE id IN ("
                "    SELECT id FROM admin_logs "
                "    ORDER BY id ASC "
                f"    LIMIT {to_delete}"
                "  ) "
                "  RETURNING 1"
                ") SELECT COUNT(*) FROM d"
            )
            deleted = int(deleted or 0)
            if deleted:
                total_deleted += deleted
                if logger:
                    logger.info(
                        f"🧹 PG: حُذف {deleted} صف من admin_logs "
                        f"(تجاوز الحد {ADMIN_LOGS_MAX_ROWS})"
                    )
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ PG cleanup admin_logs (max_rows): {e}")

    return total_deleted


async def _cleanup_old_admin_logs_sqlite(conn, logger):
    total_deleted = 0

    try:
        cutoff = (
            datetime.now(timezone.utc)
            - timedelta(days=ADMIN_LOGS_RETENTION_DAYS)
        ).strftime("%Y-%m-%d %H:%M:%S")
        cursor = await conn.execute(
            "DELETE FROM admin_logs WHERE created_at < ?",
            (cutoff,),
        )
        try:
            deleted = cursor.rowcount or 0
            total_deleted += deleted
            if logger and deleted:
                logger.info(
                    f"🧹 SQLite: حُذف {deleted} صف قديم من admin_logs "
                    f"(> {ADMIN_LOGS_RETENTION_DAYS} يوم)"
                )
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
        try:
            await conn.commit()
        except Exception:
            pass
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ SQLite cleanup admin_logs (age): {e}")

    try:
        cursor = await conn.execute("SELECT COUNT(*) FROM admin_logs")
        try:
            row = await cursor.fetchone()
            total = row[0] if row else 0
        finally:
            try:
                await cursor.close()
            except Exception:
                pass

        if total > ADMIN_LOGS_MAX_ROWS:
            to_delete = total - ADMIN_LOGS_MAX_ROWS
            cursor = await conn.execute(
                "DELETE FROM admin_logs "
                "WHERE id IN ("
                "  SELECT id FROM admin_logs "
                "  ORDER BY id ASC "
                "  LIMIT ?"
                ")",
                (to_delete,),
            )
            try:
                deleted = cursor.rowcount or 0
                total_deleted += deleted
                if logger and deleted:
                    logger.info(
                        f"🧹 SQLite: حُذف {deleted} صف من admin_logs "
                        f"(تجاوز الحد {ADMIN_LOGS_MAX_ROWS})"
                    )
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
            try:
                await conn.commit()
            except Exception:
                pass
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ SQLite cleanup admin_logs (max_rows): {e}")

    return total_deleted


async def _cleanup_old_admin_logs_mysql(conn, logger):
    total_deleted = 0

    try:
        cursor = await conn.cursor()
        try:
            await cursor.execute(
                "DELETE FROM admin_logs "
                "WHERE created_at < NOW() - "
                f"INTERVAL {ADMIN_LOGS_RETENTION_DAYS} DAY"
            )
            deleted = cursor.rowcount or 0
            total_deleted += deleted
            if logger and deleted:
                logger.info(
                    f"🧹 MySQL: حُذف {deleted} صف قديم من admin_logs "
                    f"(> {ADMIN_LOGS_RETENTION_DAYS} يوم)"
                )
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
        try:
            await conn.commit()
        except Exception:
            pass
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ MySQL cleanup admin_logs (age): {e}")

    try:
        cursor = await conn.cursor()
        try:
            await cursor.execute("SELECT COUNT(*) FROM admin_logs")
            row = await cursor.fetchone()
            total = row[0] if row else 0
        finally:
            try:
                await cursor.close()
            except Exception:
                pass

        if total > ADMIN_LOGS_MAX_ROWS:
            to_delete = total - ADMIN_LOGS_MAX_ROWS
            cursor = await conn.cursor()
            try:
                await cursor.execute(
                    "DELETE FROM admin_logs "
                    "ORDER BY id ASC "
                    f"LIMIT {to_delete}"
                )
                deleted = cursor.rowcount or 0
                total_deleted += deleted
                if logger and deleted:
                    logger.info(
                        f"🧹 MySQL: حُذف {deleted} صف من admin_logs "
                        f"(تجاوز الحد {ADMIN_LOGS_MAX_ROWS})"
                    )
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
            try:
                await conn.commit()
            except Exception:
                pass
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ MySQL cleanup admin_logs (max_rows): {e}")

    return total_deleted


# =====================================================================
# autovacuum
# =====================================================================

async def _tune_autovacuum_postgres(conn, logger):
    all_tables = list(dict.fromkeys(
        list(SMALL_TABLES_FOR_AGGRESSIVE_AUTOVACUUM)
        + list(GROWING_TABLES_FOR_MODERATE_AUTOVACUUM)
    ))
    existing = set()
    try:
        rows = await conn.fetch("""
            SELECT c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relname = ANY($1::text[])
              AND c.relkind IN ('r', 'm')
              AND n.nspname = current_schema()
        """, all_tables)
        existing = {r["relname"] for r in rows}
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ bulk fetch autovacuum targets: {e}")
        return 0

    tuned = 0
    failed = 0

    for tbl in SMALL_TABLES_FOR_AGGRESSIVE_AUTOVACUUM:
        if tbl not in existing:
            continue
        if not _is_valid_index_name(tbl):
            failed += 1
            continue
        try:
            await conn.execute(
                "ALTER TABLE {} SET ("
                "autovacuum_vacuum_scale_factor = 0.05, "
                "autovacuum_vacuum_threshold = 10, "
                "autovacuum_analyze_scale_factor = 0.02, "
                "autovacuum_analyze_threshold = 10"
                f")".format(_validate_col(tbl))
            )
            tuned += 1
        except Exception as e:
            failed += 1
            if logger:
                logger.debug(f"⚠️ PG autovacuum tune {tbl}: {e}")

    for tbl in GROWING_TABLES_FOR_MODERATE_AUTOVACUUM:
        if tbl not in existing:
            continue
        if not _is_valid_index_name(tbl):
            failed += 1
            continue
        try:
            await conn.execute(
                "ALTER TABLE {} SET ("
                "autovacuum_vacuum_scale_factor = 0.1, "
                "autovacuum_vacuum_threshold = 50, "
                "autovacuum_analyze_scale_factor = 0.05, "
                "autovacuum_analyze_threshold = 50"
                f")".format(_validate_col(tbl))
            )
            tuned += 1
        except Exception as e:
            failed += 1
            if logger:
                logger.debug(f"⚠️ PG autovacuum tune {tbl}: {e}")

    if logger and tuned:
        logger.info(
            f"⚙️ PG: ضُبط autovacuum على {tuned} جدول "
            f"({failed} فشل)"
        )
    return tuned


# ═══════════════════════════════════════════════════════════════════════
# فحص جماعي
# ═══════════════════════════════════════════════════════════════════════

async def _ensure_all_indexes_exist_sqlite(conn, logger):
    try:
        all_names = [n for _, n, _ in COMMON_INDEXES]
        placeholders = ",".join(["?"] * len(all_names))
        cursor = await conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='index' AND name IN ({})".format(placeholders),
            tuple(all_names),
        )
        try:
            rows = await cursor.fetchall()
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
        existing = {r[0] for r in rows}
        missing = [n for n in all_names if n not in existing]
        if not missing:
            return 0

        if logger:
            logger.warning(
                f"⚠️ SQLite: {len(missing)} فهرس مفقود في fast-path "
                f"— إعادة إنشاء"
            )

        created = 0
        failed = 0
        failed_names = []
        for idx_name in missing:
            if not _is_valid_index_name(idx_name):
                failed += 1
                failed_names.append(f"{idx_name}(invalid)")
                continue
            cols = _get_expected_cols_for_index(idx_name, "sqlite")
            if not cols:
                failed += 1
                failed_names.append(f"{idx_name}(no-cols)")
                continue
            try:
                await conn.execute(
                    f"CREATE INDEX IF NOT EXISTS {idx_name} ON {cols}"
                )
                created += 1
            except Exception as e:
                failed += 1
                failed_names.append(idx_name)
                if logger:
                    logger.warning(
                        f"⚠️ SQLite fast-path فهرس {idx_name}: {e}"
                    )
        if created:
            try:
                await conn.commit()
            except Exception:
                pass
        if logger and created:
            logger.info(
                f"✅ SQLite fast-path: أُعيد إنشاء {created} فهرس "
                f"({failed} فشل)"
            )
        if logger and failed_names:
            logger.warning(
                f"⚠️ SQLite fast-path: فهارس فشلت ({len(failed_names)}): "
                f"{failed_names[:10]}"
            )
        return created
    except Exception as e:
        if logger:
            logger.warning(
                f"⚠️ _ensure_all_indexes_exist_sqlite: {e}",
                exc_info=True,
            )
        return 0


async def _ensure_all_indexes_exist_mysql(conn, logger):
    try:
        tables = set(t for t, _, _ in COMMON_INDEXES)
        try:
            existing_pairs = await _fetch_existing_indexes_mysql(
                conn, list(tables)
            )
        except Exception as e:
            if logger:
                logger.warning(f"⚠️ MySQL fetch indexes: {e}")
            return 0

        existing = existing_pairs
        missing = [
            (t, n, c) for t, n, c in COMMON_INDEXES
            if (t, n) not in existing and n not in MYSQL_SKIP_INDEXES
        ]
        if not missing:
            return 0

        if logger:
            logger.warning(
                f"⚠️ MySQL: {len(missing)} فهرس مفقود في fast-path "
                f"— إعادة إنشاء"
            )

        created = 0
        failed = 0
        failed_names = []
        for _table, idx_name, cols in missing:
            if not _is_valid_index_name(idx_name):
                failed += 1
                failed_names.append(f"{idx_name}(invalid)")
                continue
            adapted = _adapt_cols_for_db(cols, "mysql")
            if not adapted:
                failed += 1
                failed_names.append(f"{idx_name}(no-adapt)")
                continue
            try:
                await conn.execute(
                    f"CREATE INDEX {idx_name} ON {adapted}"
                )
                created += 1
            except Exception as e:
                err_msg = str(e).lower()
                if (
                    "duplicate" in err_msg
                    or "already exists" in err_msg
                    or "1061" in err_msg
                ):
                    continue
                failed += 1
                failed_names.append(idx_name)
                if logger:
                    logger.warning(
                        f"⚠️ MySQL fast-path فهرس {idx_name}: {e}"
                    )
        if logger and created:
            logger.info(
                f"✅ MySQL fast-path: أُنشئ {created} فهرس "
                f"({failed} فشل)"
            )
        if logger and failed_names:
            logger.warning(
                f"⚠️ MySQL fast-path: فهارس فشلت ({len(failed_names)}): "
                f"{failed_names[:10]}"
            )
        return created
    except Exception as e:
        if logger:
            logger.warning(
                f"⚠️ _ensure_all_indexes_exist_mysql: {e}",
                exc_info=True,
            )
        return 0


# =====================================================================
# ANALYZE سريع
# =====================================================================

async def _quick_analyze_postgres(conn, logger):
    try:
        done = 0
        for tbl in MAINTENANCE_TABLES:
            if not _is_valid_index_name(tbl):
                continue
            try:
                await conn.execute("ANALYZE {}".format(_validate_col(tbl)))
                done += 1
            except Exception as e:
                if logger:
                    logger.debug(f"⚠️ ANALYZE {tbl}: {e}")
        if logger and done:
            logger.info(f"📊 PG: ANALYZE على {done} جدول")
        return done
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ _quick_analyze_postgres: {e}")
        return 0


# =====================================================================
# VACUUM ذكي على MVs المتسخة
# =====================================================================

async def _vacuum_dirty_mvs_postgres(conn, logger, min_dead: int = 10):
    try:
        pg_version = await _get_pg_version_cached(conn, logger)

        try:
            rows = await conn.fetch("""
                SELECT c.relname AS name,
                       COALESCE(s.n_dead_tup, 0) AS dead,
                       COALESCE(s.n_live_tup, 0) AS live
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                LEFT JOIN pg_stat_all_tables s ON s.relid = c.oid
                WHERE n.nspname = current_schema()
                  AND c.relkind = 'm'
                  AND COALESCE(s.n_dead_tup, 0) >= $1
                ORDER BY COALESCE(s.n_dead_tup, 0) DESC
            """, min_dead)
        except Exception as e:
            if logger:
                logger.debug(f"⚠️ PG: فشل جلب MVs المتسخة: {e}")
            rows = []

        if not rows:
            if logger:
                logger.debug(
                    "🧹 PG: لا MVs متسخة (dead < %d)", min_dead
                )
            return 0

        if logger:
            logger.info(
                f"🧹 PG: وُجد {len(rows)} MV متسخ — بدء VACUUM..."
            )

        cleaned = 0
        analyzed = 0
        failed = 0

        for r in rows:
            name = r["name"]
            dead = r["dead"]
            live = r["live"]

            if not _is_valid_index_name(name):
                failed += 1
                if logger:
                    logger.warning(
                        f"⚠️ PG: اسم MV غير صالح — تخطي: {name!r}"
                    )
                continue

            if pg_version >= 14:
                try:
                    await conn.execute(f'VACUUM "{name}"')
                    cleaned += 1
                    if logger:
                        logger.info(
                            f"✅ PG: VACUUM على MV {name} "
                            f"(dead={dead}, live={live})"
                        )
                except Exception as e:
                    err = str(e).lower()
                    if "cannot run inside a transaction" in err:
                        if logger:
                            logger.debug(
                                f"⚠️ VACUUM MV {name}: داخل tx — تخطي"
                            )
                    else:
                        failed += 1
                        if logger:
                            logger.debug(f"⚠️ VACUUM MV {name}: {e}")

                try:
                    await conn.execute(f'ANALYZE "{name}"')
                    analyzed += 1
                    if logger:
                        logger.debug(
                            f"📊 PG: ANALYZE على MV {name}"
                        )
                except Exception as e:
                    if logger:
                        logger.debug(f"⚠️ ANALYZE MV {name}: {e}")
            else:
                try:
                    await conn.execute(f'ANALYZE "{name}"')
                    analyzed += 1
                    if logger:
                        logger.info(
                            f"📊 PG: ANALYZE على MV {name} "
                            f"(PG {pg_version} < 14)"
                        )
                except Exception as e:
                    failed += 1
                    if logger:
                        logger.debug(f"⚠️ ANALYZE MV {name}: {e}")

            try:
                await asyncio.sleep(VACUUM_INTER_TABLE_DELAY_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

        if logger and (cleaned or analyzed):
            logger.info(
                f"✅ PG: MVs — VACUUM={cleaned}, ANALYZE={analyzed}, "
                f"فشل={failed} (PG {pg_version})"
            )
        return cleaned + analyzed
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if logger:
            logger.debug(f"_vacuum_dirty_mvs_postgres: {e}")
        return 0


# =====================================================================
# فحص الاستعلامات النشطة
# =====================================================================

async def _pg_has_active_query_on(conn, table_name: str) -> bool:
    if not _is_valid_index_name(table_name):
        return False
    try:
        pattern = r"\m" + table_name + r"\M"
        row = await conn.fetchval("""
            SELECT EXISTS(
                SELECT 1 FROM pg_stat_activity
                WHERE state = 'active'
                  AND pid <> pg_backend_pid()
                  AND query ~* $1
            )
        """, pattern)
        return bool(row)
    except Exception:
        try:
            row = await conn.fetchval("""
                SELECT EXISTS(
                    SELECT 1 FROM pg_stat_activity
                    WHERE state = 'active'
                      AND pid <> pg_backend_pid()
                      AND query ILIKE $1
                )
            """, f"% {table_name} %")
            return bool(row)
        except Exception:
            return False


async def _run_maintenance_postgres(
    conn, logger,
    in_transaction: bool = False,
):
    try:
        # 🆕 v7.9.15: فحص الـ hypertables المشوّهة (مرة واحدة فقط)
        if not in_transaction:
            try:
                await _dehypertable_if_needed_postgres(conn, logger)
            except Exception as _dht_e:
                if logger:
                    logger.debug(
                        f"dehypertable check (maintenance): {_dht_e}"
                    )

        pg_version = await _get_pg_version_cached(conn, logger)

        try:
            last_val = await conn.fetchval(
                "SELECT value FROM settings WHERE key = 'last_maintenance_at'"
            )
        except Exception:
            last_val = None

        if last_val:
            try:
                last_dt = datetime.fromisoformat(str(last_val))
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - last_dt).total_seconds()
                if age < MAINTENANCE_INTERVAL_SECONDS:
                    if logger:
                        logger.debug(
                            f"⏩ PG maintenance: تخطي (آخر صيانة منذ "
                            f"{age / 3600:.1f}h)"
                        )
                    return 0
            except (ValueError, TypeError):
                pass

        all_objects: list = []
        try:
            rows = await conn.fetch("""
                SELECT c.relname AS name,
                       c.relkind AS kind
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = current_schema()
                  AND c.relkind IN ('r', 'm')
                ORDER BY c.relkind DESC, c.relname
            """)
            all_objects = [r["name"] for r in rows]
        except Exception as e:
            if logger:
                logger.debug(f"⚠️ PG fetch relations: {e}")
            all_objects = list(MAINTENANCE_TABLES)

        merged_targets = list(dict.fromkeys(
            list(MAINTENANCE_TABLES) + all_objects
        ))

        if logger:
            mode = "ANALYZE فقط (داخل tx)" if in_transaction else "VACUUM+ANALYZE"
            logger.info(
                f"🧹 PG: بدء {mode} على {len(merged_targets)} كائن..."
            )

        done = 0
        analyzed = 0
        failed = 0
        skipped_busy = 0

        for tbl in merged_targets:
            if not _is_valid_index_name(tbl):
                failed += 1
                continue

            if not in_transaction:
                try:
                    busy = await _pg_has_active_query_on(conn, tbl)
                    if busy:
                        skipped_busy += 1
                        if logger:
                            logger.debug(
                                "⏩ FIX-C12d: تخطي VACUUM {} "
                                f"(استعلام نشط)".format(_validate_col(tbl))
                            )
                        continue
                except Exception:
                    pass

            try:
                is_mv = await conn.fetchval(
                    "SELECT c.relkind = 'm' FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relname = $1 "
                    "  AND n.nspname = current_schema()",
                    tbl,
                )
            except Exception:
                is_mv = False

            try:
                if in_transaction:
                    await conn.execute('ANALYZE "{}"'.format(_validate_col(tbl)))
                    analyzed += 1
                elif is_mv:
                    if pg_version >= 14:
                        try:
                            await conn.execute('VACUUM "{}"'.format(_validate_col(tbl)))
                            done += 1
                        except Exception as _ve:
                            if logger:
                                logger.debug(
                                    f"⚠️ VACUUM MV {tbl}: {_ve}"
                                )
                    try:
                        await conn.execute('ANALYZE "{}"'.format(_validate_col(tbl)))
                        analyzed += 1
                    except Exception as _ae:
                        if logger:
                            logger.debug(
                                f"⚠️ ANALYZE MV {tbl}: {_ae}"
                            )
                else:
                    await conn.execute(
                        "VACUUM (ANALYZE, SKIP_LOCKED) {}".format(_validate_col(tbl))
                    )
                    done += 1
            except Exception as e:
                failed += 1
                if logger:
                    logger.debug(f"⚠️ VACUUM {tbl}: {e}")

            try:
                await asyncio.sleep(VACUUM_INTER_TABLE_DELAY_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

        mvs_cleaned = 0
        if not in_transaction:
            try:
                mvs_cleaned = await _vacuum_dirty_mvs_postgres(
                    conn, logger, min_dead=10
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if logger:
                    logger.debug(f"⚠️ _vacuum_dirty_mvs_postgres: {e}")

        if not in_transaction:
            try:
                await conn.execute(
                    "INSERT INTO settings (key, value) VALUES ($1, $2) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    "last_maintenance_at",
                    _now_utc_iso_aware(),
                )
            except Exception as e:
                if logger:
                    logger.debug(f"⚠️ record maintenance time: {e}")

        if logger and (done or analyzed or skipped_busy):
            logger.info(
                f"✅ PG: VACUUM={done}, ANALYZE={analyzed}, "
                f"فشل={failed}, تخطي (مشغول)={skipped_busy}, "
                f"MVs إضافي={mvs_cleaned} (PG {pg_version})"
            )
        return done + analyzed
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if logger:
            logger.warning(
                f"⚠️ _run_maintenance_postgres: {e}", exc_info=True
            )
        return 0


async def _run_maintenance_sqlite(conn, logger):
    try:
        try:
            cursor = await conn.execute(
                "SELECT value FROM settings WHERE key = 'last_maintenance_at'"
            )
            try:
                row = await cursor.fetchone()
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
        except Exception:
            row = None

        last_val = row[0] if row else None
        if last_val:
            try:
                last_dt = datetime.fromisoformat(str(last_val))
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - last_dt).total_seconds()
                if age < MAINTENANCE_INTERVAL_SECONDS:
                    return 0
            except (ValueError, TypeError):
                pass

        if logger:
            logger.info("🧹 SQLite: بدء VACUUM + ANALYZE...")

        try:
            await conn.execute("VACUUM")
        except Exception as e:
            if logger:
                logger.debug(f"⚠️ SQLite VACUUM: {e}")

        try:
            await conn.execute("ANALYZE")
        except Exception as e:
            if logger:
                logger.debug(f"⚠️ SQLite ANALYZE: {e}")

        try:
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                ("last_maintenance_at", _now_utc_iso_aware()),
            )
            await conn.commit()
        except Exception:
            pass

        if logger:
            logger.info("✅ SQLite: VACUUM + ANALYZE مكتمل")
        return 1
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ _run_maintenance_sqlite: {e}")
        return 0


async def _run_maintenance_mysql(conn, logger):
    try:
        try:
            cursor = await conn.cursor()
            try:
                await cursor.execute(
                    "SELECT `value` FROM settings "
                    "WHERE `key` = 'last_maintenance_at'"
                )
                row = await cursor.fetchone()
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
        except Exception:
            row = None

        last_val = row[0] if row else None
        if last_val:
            try:
                last_dt = datetime.fromisoformat(str(last_val))
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - last_dt).total_seconds()
                if age < MAINTENANCE_INTERVAL_SECONDS:
                    return 0
            except (ValueError, TypeError):
                pass

        if logger:
            logger.info("🧹 MySQL: بدء ANALYZE...")

        done = 0
        for tbl in MAINTENANCE_TABLES:
            if not _is_valid_index_name(tbl):
                continue
            try:
                await conn.execute("ANALYZE TABLE `{}`".format(_validate_col(tbl)))
                done += 1
            except Exception as e:
                if logger:
                    logger.debug(f"⚠️ ANALYZE {tbl}: {e}")
            try:
                await asyncio.sleep(VACUUM_INTER_TABLE_DELAY_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

        try:
            cursor = await conn.cursor()
            try:
                await cursor.execute(
                    "INSERT INTO settings (`key`, `value`) VALUES (%s, %s) "
                    "ON DUPLICATE KEY UPDATE `value` = VALUES(`value`)",
                    ("last_maintenance_at", _now_utc_iso_aware()),
                )
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass
            await conn.commit()
        except Exception:
            pass

        if logger and done:
            logger.info(f"✅ MySQL: ANALYZE على {done} جدول")
        return done
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ _run_maintenance_mysql: {e}")
        return 0

# ═════════════════════════════════════════════════════════════════════
# 🆕 v9.7.34-PG-KEY-REPAIR: مواصفات قيود المفاتيح المتوقعة + دالة الإصلاح
# =====================================================================
# السبب: قاعدة هُجّرت من SQLite قد تفقد قيود PRIMARY KEY/UNIQUE (مثل
# group_security.chat_id) فتتراكم صفوف مكررة ويفشل إنشاء group_security_pkey
# عند الاستعادة (psql: ERROR: could not create unique index "group_security_pkey"
# DETAIL: Key (chat_id)=(...) is duplicated). الإصلاح هنا يجري في كل إقلاع.
# ═════════════════════════════════════════════════════════════════════

# (table, kind, columns) — مطابقة لقائمة CREATE TABLE في
# create_tables_postgres (45 جدولاً). فهرس idx_posts_unique التعبيري
# مستثنى عمداً (تعبيرات COALESCE لا تُدار هنا).
PG_KEY_CONSTRAINTS = (
    ("schema_version", "PRIMARY KEY", ["version"]),
    ("users", "PRIMARY KEY", ["user_id"]),
    ("users", "UNIQUE", ["referral_code"]),
    ("user_channels", "PRIMARY KEY", ["id"]),
    ("user_channels", "UNIQUE", ["user_id", "channel_id"]),
    ("posts", "PRIMARY KEY", ["id"]),
    ("schedule", "PRIMARY KEY", ["channel_db_id"]),
    ("last_publish", "PRIMARY KEY", ["channel_db_id"]),
    ("bot_groups", "PRIMARY KEY", ["chat_id"]),
    ("chat_locks", "PRIMARY KEY", ["chat_id"]),
    ("user_groups_link", "PRIMARY KEY", ["user_id", "chat_id"]),
    ("group_admins", "PRIMARY KEY", ["chat_id", "user_id"]),
    ("hidden_owner_groups", "PRIMARY KEY", ["chat_id", "owner_id"]),
    ("hidden_admins", "PRIMARY KEY", ["chat_id", "admin_id"]),
    ("anonymous_admins", "PRIMARY KEY", ["chat_id", "anonymous_id"]),
    ("group_security", "PRIMARY KEY", ["chat_id"]),
    ("banned_words", "PRIMARY KEY", ["id"]),
    ("banned_words", "UNIQUE", ["word", "chat_id"]),
    ("auto_replies", "PRIMARY KEY", ["chat_id", "keyword"]),
    ("auto_reply_settings", "PRIMARY KEY", ["chat_id"]),
    ("support_tickets", "PRIMARY KEY", ["id"]),
    ("bot_admins", "PRIMARY KEY", ["user_id"]),
    ("bot_addition_log", "PRIMARY KEY", ["id"]),
    ("settings", "PRIMARY KEY", ["key"]),
    ("referrals", "PRIMARY KEY", ["id"]),
    ("referrals", "UNIQUE", ["referrer_id", "referred_id"]),
    ("referral_rewards", "PRIMARY KEY", ["user_id"]),
    ("user_reminder_settings", "PRIMARY KEY", ["user_id"]),
    ("user_translation", "PRIMARY KEY", ["user_id"]),
    ("contests", "PRIMARY KEY", ["id"]),
    ("contest_participants", "PRIMARY KEY", ["id"]),
    ("contest_participants", "UNIQUE", ["user_id", "contest_id"]),
    ("contest_winners", "PRIMARY KEY", ["id"]),
    ("admin_logs", "PRIMARY KEY", ["id"]),
    ("user_warnings", "PRIMARY KEY", ["user_id", "chat_id"]),
    ("user_violations", "PRIMARY KEY", ["user_id", "chat_id"]),
    ("group_rules", "PRIMARY KEY", ["chat_id"]),
    ("user_messages", "PRIMARY KEY", ["user_id", "chat_id"]),
    ("scheduled_posts", "PRIMARY KEY", ["id"]),
    ("sentiment_history", "PRIMARY KEY", ["id"]),
    ("plans", "PRIMARY KEY", ["id"]),
    ("plans", "UNIQUE", ["name"]),
    ("subscriptions", "PRIMARY KEY", ["id"]),
    ("invoices", "PRIMARY KEY", ["id"]),
    ("invoices", "UNIQUE", ["number"]),
    ("payment_logs", "PRIMARY KEY", ["id"]),
    ("user_penalties", "PRIMARY KEY", ["id"]),
    ("violation_penalties", "PRIMARY KEY", ["chat_id", "violation_type"]),
    ("gift_codes", "PRIMARY KEY", ["id"]),
    ("gift_codes", "UNIQUE", ["code"]),
    ("user_points", "PRIMARY KEY", ["user_id"]),
    ("penalty_archive", "PRIMARY KEY", ["id"]),
    ("auto_blocked_sources", "PRIMARY KEY", ["source_id"]),
)


async def _repair_missing_key_constraints_postgres(conn, logger) -> int:
    """🆕 v9.7.34-PG-KEY-REPAIR: إعادة بناء قيود PK/UNIQUE المفقودة.

    قواعد هُجّرت من SQLite قد تفقد قيود المفاتيح فتتراكم صفوف مكررة
    (chat_id واحد بعدة صفوف) ويفشل بناء group_security_pkey عند
    الاستعادة. يعمل في كل إقلاع (idempotent):
      1) يجلب الجداول والفهارس الحالية من pg_index.
      2) يزيل النسخ المتطابقة فقط؛ يحافظ على NULL في UNIQUE وعلى
         الصفوف ذات البيانات المتعارضة أو NULL في PRIMARY KEY.
      3) يتخطى القيد المتعذر إصلاحه ويسجل السبب بدلاً من إسقاط بيانات بصمت.
    يعيد عدد القيود التي أُضيفت.
    """
    try:
        tables = {
            r["tablename"] for r in await conn.fetch(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = current_schema()")
        }
        if not tables:
            return 0

        idx_rows = await conn.fetch("""
            SELECT t.relname AS tbl,
                   i.indisprimary AS is_pk,
                   i.indisunique AS is_uniq,
                   i.indisvalid AS is_valid,
                   (i.indpred IS NOT NULL) AS is_partial,
                   (i.indexprs IS NOT NULL) AS has_expressions,
                   c.relname AS idx_name,
                   (SELECT string_agg(a.attname, ',' ORDER BY k.ord)
                      FROM unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
                      JOIN pg_attribute a
                        ON a.attrelid = t.oid AND a.attnum = k.attnum
                     WHERE k.ord <= i.indnkeyatts
                   ) AS cols
            FROM pg_index i
            JOIN pg_class c ON c.oid = i.indexrelid
            JOIN pg_class t ON t.oid = i.indrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            WHERE n.nspname = current_schema()
        """)
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ v9.7.34 key-repair introspect: {e}")
        return 0

    existing = {}
    for r in idx_rows:
        tbl = r["tbl"]
        cols = [c.strip() for c in (r["cols"] or "").split(",") if c.strip()]
        existing.setdefault(tbl, []).append({
            "is_pk": bool(r["is_pk"]),
            "is_uniq": bool(r["is_uniq"]),
            "is_valid": bool(r["is_valid"]),
            "is_partial": bool(r["is_partial"]),
            "has_expressions": bool(r["has_expressions"]),
            "name": r["idx_name"],
            "cols": cols,
        })

    repaired = 0
    dups_removed = 0
    invalid_dropped = 0

    for table, kind, cols in PG_KEY_CONSTRAINTS:
        if table not in tables:
            continue
        # Validate identifiers before building SQL.
        if not _is_valid_index_name(table):
            if logger:
                logger.warning(f"⚠️ v9.7.34: skip unsafe table name: {table!r}")
            continue
        if not all(_is_valid_index_name(c) for c in cols):
            if logger:
                logger.warning(f"⚠️ v9.7.34: skip unsafe cols on {table}: {cols}")
            continue
        want = set(cols)
        matches = [
            entry for entry in existing.get(table, [])
            if set(entry["cols"]) == want
            and not entry["is_partial"]
            and not entry["has_expressions"]
            and (
                entry["is_pk"]
                if kind == "PRIMARY KEY"
                else entry["is_uniq"]
            )
        ]
        if any(entry["is_valid"] for entry in matches):
            continue

        cols_sql = ", ".join(cols)
        nonnull_where = " AND ".join(
            column + " IS NOT NULL" for column in cols
        )
        table_dups_removed = 0
        table_invalid_dropped = 0
        try:
            async with conn.transaction():
                # Keep the check/delete/constraint sequence atomic against writes.
                await conn.execute("SET LOCAL lock_timeout = '5s'")
                await conn.execute(
                    "LOCK TABLE " + table +
                    " IN SHARE ROW EXCLUSIVE MODE"
                )

                # PRIMARY KEY cannot contain NULL; preserve such rows and
                # skip this constraint instead of deleting them.
                if kind == "PRIMARY KEY":
                    has_null_pk = await conn.fetchval(
                        ("SELECT EXISTS (SELECT 1 FROM {t} WHERE {nulls})").format(
                            t=table,
                            nulls=" OR ".join(
                                column + " IS NULL" for column in cols
                            ),
                        )
                    )
                    if has_null_pk:
                        if logger:
                            logger.error(
                                "KEY-REPAIR-SKIPPED table=%s kind=PRIMARY KEY "
                                "reason=null_key_rows_preserved",
                                table,
                            )
                        continue

                # Never choose arbitrarily between different records sharing
                # the same non-NULL unique key.
                has_conflicting_duplicates = await conn.fetchval(
                    ("SELECT EXISTS ("
                     " SELECT 1 FROM {t} AS _relax_dedup "
                     " WHERE {nonnull} GROUP BY {c} "
                     " HAVING COUNT(*) > 1 "
                     " AND COUNT(DISTINCT to_jsonb(_relax_dedup)) > 1"
                     ")").format(
                        t=table, nonnull=nonnull_where, c=cols_sql
                    )
                )
                if has_conflicting_duplicates:
                    if logger:
                        logger.error(
                            "KEY-REPAIR-SKIPPED table=%s kind=%s "
                            "reason=conflicting_duplicate_rows_preserved",
                            table, kind,
                        )
                    continue

                # Drop an invalid index only after proving the repair is safe.
                for entry in matches:
                    if not entry["is_valid"]:
                        index_name = entry["name"]
                        if not _is_valid_index_name(index_name):
                            continue
                        await conn.execute(
                            "DROP INDEX IF EXISTS " + index_name
                        )
                        table_invalid_dropped += 1

                # UNIQUE permits multiple NULL keys; exclude them from cleanup.
                deleted = await conn.fetchval(
                    ("WITH d AS ("
                     "  DELETE FROM {t} WHERE ctid IN ("
                     "    SELECT ctid FROM ("
                     "      SELECT ctid, ROW_NUMBER() OVER ("
                     "        PARTITION BY {c} ORDER BY ctid DESC) rn"
                     "      FROM {t} WHERE {nonnull}"
                     "    ) x WHERE rn > 1"
                     "  ) RETURNING 1"
                     ") SELECT COUNT(*) FROM d").format(
                        t=table, c=cols_sql, nonnull=nonnull_where
                    )
                )
                table_dups_removed = int(deleted or 0)

                if kind == "PRIMARY KEY":
                    name = table + "_pkey"
                    statement = (
                        "ALTER TABLE " + table + " ADD CONSTRAINT " + name +
                        " PRIMARY KEY (" + cols_sql + ")"
                    )
                else:
                    name = table + "_" + "_".join(cols) + "_key"
                    statement = (
                        "ALTER TABLE " + table + " ADD CONSTRAINT " + name +
                        " UNIQUE (" + cols_sql + ")"
                    )
                await conn.execute(statement)

            # Count only changes committed by the transaction.
            repaired += 1
            dups_removed += table_dups_removed
            invalid_dropped += table_invalid_dropped
            if logger:
                logger.info(
                    f"🔧 v9.7.34: أُضيف القيد {name} على {table} "
                    f"(حُذف {table_dups_removed} صف متطابق مكرر)"
                )
        except Exception as e:
            if logger:
                logger.warning(
                    f"⚠️ v9.7.34: فشل قيد {kind} على "
                    f"{table}({cols_sql}): {e}"
                )

    if logger and (repaired or dups_removed or invalid_dropped):
        logger.info(
            f"✅ v9.7.34 key-repair: قيود أُضيفت={repaired}، "
            f"صفوف مكررة حُذفت={dups_removed}، "
            f"فهارس غير صالحة حُذفت={invalid_dropped}"
        )
    return repaired



# =====================================================================
# Migrations — إضافة أعمدة مفقودة
# =====================================================================

_GROUP_SECURITY_NEW_COLUMNS = [
    ("violation_penalty", "TEXT DEFAULT 'mute'"),
    ("violation_penalty_explicit", "INTEGER DEFAULT 0"),
    ("violation_penalty_duration", "INTEGER DEFAULT 3600"),
    ("delete_at_channel", "INTEGER DEFAULT 0"),
    ("delete_tg_scheme", "INTEGER DEFAULT 1"),
    ("delete_button_links", "INTEGER DEFAULT 1"),
    ("delete_emails", "INTEGER DEFAULT 0"),
    ("delete_protected_any", "INTEGER DEFAULT 0"),
    ("delete_postbot_pattern", "INTEGER DEFAULT 0"),
    ("delete_protected_forward", "INTEGER DEFAULT 0"),
]

_CONTESTS_NEW_COLUMNS = [
    ("contest_type", "TEXT DEFAULT 'raffle'"),
    ("question", "TEXT DEFAULT ''"),
    ("correct_answer", "TEXT DEFAULT ''"),
]

_USER_CHANNELS_NEW_COLUMNS = [
    ("removed_at", "TEXT DEFAULT NULL"),
    ("removal_reason", "TEXT DEFAULT NULL"),
]

_BANNED_WORDS_NEW_COLUMNS = [
    ("added_by", "BIGINT DEFAULT 0"),
]

_AUTO_REPLIES_NEW_COLUMNS = [
    ("added_by", "BIGINT DEFAULT 0"),
]


async def _migrate_missing_columns_sqlite(conn, logger):
    checked = 0
    added = 0

    await _ensure_auto_blocked_table_sqlite(conn, logger)

    for col_name, col_def in _GROUP_SECURITY_NEW_COLUMNS:
        checked += 1
        try:
            await conn.execute(
                _safe_add_column_sql("group_security", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ SQLite: أُضيف عمود {col_name} (group_security)"
                )
        except Exception as e:
            err = str(e).lower()
            if "duplicate" in err or "already exists" in err:
                continue
            if logger:
                logger.warning(f"⚠️ SQLite migration {col_name}: {e}")

    for col_name, col_def in _CONTESTS_NEW_COLUMNS:
        checked += 1
        try:
            await conn.execute(
                _safe_add_column_sql("contests", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ SQLite: أُضيف عمود {col_name} (contests)"
                )
        except Exception as e:
            err = str(e).lower()
            if "duplicate" in err or "already exists" in err:
                continue
            if logger:
                logger.warning(
                    f"⚠️ SQLite migration contests.{col_name}: {e}"
                )

    for col_name, col_def in _USER_CHANNELS_NEW_COLUMNS:
        checked += 1
        try:
            await conn.execute(
                _safe_add_column_sql("user_channels", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ SQLite: أُضيف عمود {col_name} "
                    "(user_channels — Soft Delete)"
                )
        except Exception as e:
            err = str(e).lower()
            if "duplicate" in err or "already exists" in err:
                continue
            if logger:
                logger.warning(
                    f"⚠️ SQLite migration user_channels.{col_name}: {e}"
                )

    for col_name, col_def in _BANNED_WORDS_NEW_COLUMNS:
        checked += 1
        try:
            await conn.execute(
                _safe_add_column_sql("banned_words", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ SQLite: أُضيف عمود {col_name} (banned_words)"
                )
        except Exception as e:
            err = str(e).lower()
            if "duplicate" in err or "already exists" in err:
                continue
            if logger:
                logger.warning(
                    f"⚠️ SQLite migration banned_words.{col_name}: {e}"
                )

    for col_name, col_def in _AUTO_REPLIES_NEW_COLUMNS:
        checked += 1
        try:
            await conn.execute(
                _safe_add_column_sql("auto_replies", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ SQLite: أُضيف عمود {col_name} (auto_replies)"
                )
        except Exception as e:
            err = str(e).lower()
            if "duplicate" in err or "already exists" in err:
                continue
            if logger:
                logger.warning(
                    f"⚠️ SQLite migration auto_replies.{col_name}: {e}"
                )

    if added:
        await conn.commit()
    if logger and checked:
        logger.debug(
            f"📊 SQLite migration: فُحص {checked}، أُضيف {added}"
        )
    return added


async def _migrate_missing_columns_postgres(conn, logger):
    checked = 0
    added = 0
    skipped = 0

    await _ensure_auto_blocked_table_postgres(conn, logger)

    for col_name, col_def in _GROUP_SECURITY_NEW_COLUMNS:
        try:
            exists = await conn.fetchval(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'group_security' "
                "AND column_name = $1 "
                "AND table_schema = current_schema()",
                col_name,
            )
            checked += 1
            if exists:
                skipped += 1
                continue

            await conn.execute(
                _safe_add_column_sql("group_security", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ PG: أُضيف عمود {col_name} (group_security)"
                )
        except Exception as e:
            if logger:
                logger.warning(f"⚠️ PG migration {col_name}: {e}")

    for col_name, col_def in _CONTESTS_NEW_COLUMNS:
        try:
            exists = await conn.fetchval(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'contests' "
                "AND column_name = $1 "
                "AND table_schema = current_schema()",
                col_name,
            )
            checked += 1
            if exists:
                skipped += 1
                continue

            await conn.execute(
                _safe_add_column_sql("contests", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ PG: أُضيف عمود {col_name} (contests)"
                )
        except Exception as e:
            if logger:
                logger.warning(
                    f"⚠️ PG migration contests.{col_name}: {e}"
                )

    _pg_user_channels_cols = [
        ("removed_at", "TIMESTAMP DEFAULT NULL"),
        ("removal_reason", "TEXT DEFAULT NULL"),
    ]
    for col_name, col_def in _pg_user_channels_cols:
        try:
            exists = await conn.fetchval(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'user_channels' "
                "AND column_name = $1 "
                "AND table_schema = current_schema()",
                col_name,
            )
            checked += 1
            if exists:
                skipped += 1
                continue

            await conn.execute(
                _safe_add_column_sql("user_channels", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ PG: أُضيف عمود {col_name} "
                    "(user_channels — Soft Delete)"
                )
        except Exception as e:
            if logger:
                logger.warning(
                    f"⚠️ PG migration user_channels.{col_name}: {e}"
                )

    for col_name, col_def in _BANNED_WORDS_NEW_COLUMNS:
        try:
            exists = await conn.fetchval(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'banned_words' "
                "AND column_name = $1 "
                "AND table_schema = current_schema()",
                col_name,
            )
            checked += 1
            if exists:
                skipped += 1
                continue

            await conn.execute(
                _safe_add_column_sql("banned_words", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ PG: أُضيف عمود {col_name} (banned_words) "
                    f"— BW-MIG-1"
                )
        except Exception as e:
            if logger:
                logger.warning(
                    f"⚠️ PG migration banned_words.{col_name}: {e}"
                )

    for col_name, col_def in _AUTO_REPLIES_NEW_COLUMNS:
        try:
            exists = await conn.fetchval(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'auto_replies' "
                "AND column_name = $1 "
                "AND table_schema = current_schema()",
                col_name,
            )
            checked += 1
            if exists:
                skipped += 1
                continue

            await conn.execute(
                _safe_add_column_sql("auto_replies", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ PG: أُضيف عمود {col_name} (auto_replies) "
                    f"— BW-MIG-2"
                )
        except Exception as e:
            if logger:
                logger.warning(
                    f"⚠️ PG migration auto_replies.{col_name}: {e}"
                )

    if logger and checked:
        logger.debug(
            f"📊 PG migration: فُحص {checked}، "
            f"أُضيف {added}، موجود مسبقاً {skipped}"
        )
    return added


async def _migrate_missing_columns_mysql(conn, logger):
    checked = 0
    added = 0
    skipped = 0

    await _ensure_auto_blocked_table_mysql(conn, logger)

    _mysql_group_security_cols = [
        ("violation_penalty", "VARCHAR(50) DEFAULT 'mute'"),
        ("violation_penalty_explicit", "TINYINT(1) DEFAULT 0"),
        ("violation_penalty_duration", "INT DEFAULT 3600"),
        ("delete_at_channel", "TINYINT(1) DEFAULT 0"),
        ("delete_tg_scheme", "TINYINT(1) DEFAULT 1"),
        ("delete_button_links", "TINYINT(1) DEFAULT 1"),
        ("delete_emails", "TINYINT(1) DEFAULT 0"),
        ("delete_protected_any", "TINYINT(1) DEFAULT 0"),
        ("delete_postbot_pattern", "TINYINT(1) DEFAULT 0"),
        ("delete_protected_forward", "TINYINT(1) DEFAULT 0"),
    ]

    for col_name, col_def in _mysql_group_security_cols:
        checked += 1
        try:
            cursor = await conn.cursor()
            try:
                await cursor.execute(
                    "SELECT COUNT(*) FROM information_schema.columns "
                    "WHERE TABLE_SCHEMA = DATABASE() "
                    "AND TABLE_NAME = 'group_security' "
                    "AND COLUMN_NAME = %s",
                    (col_name,),
                )
                row = await cursor.fetchone()
                exists = row and row[0] > 0
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass

            if exists:
                skipped += 1
                continue

            await conn.execute(
                _safe_add_column_sql("group_security", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ MySQL: أُضيف عمود {col_name} (group_security)"
                )
        except Exception as e:
            if logger:
                logger.warning(f"⚠️ MySQL migration {col_name}: {e}")

    for col_name, col_def in _CONTESTS_NEW_COLUMNS:
        checked += 1
        try:
            cursor = await conn.cursor()
            try:
                await cursor.execute(
                    "SELECT COUNT(*) FROM information_schema.columns "
                    "WHERE TABLE_SCHEMA = DATABASE() "
                    "AND TABLE_NAME = 'contests' "
                    "AND COLUMN_NAME = %s",
                    (col_name,),
                )
                row = await cursor.fetchone()
                exists = row and row[0] > 0
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass

            if exists:
                skipped += 1
                continue

            await conn.execute(
                _safe_add_column_sql("contests", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ MySQL: أُضيف عمود {col_name} (contests)"
                )
        except Exception as e:
            if logger:
                logger.warning(
                    f"⚠️ MySQL migration contests.{col_name}: {e}"
                )

    _mysql_user_channels_cols = [
        ("removed_at", "DATETIME DEFAULT NULL"),
        ("removal_reason", "VARCHAR(50) DEFAULT NULL"),
    ]
    for col_name, col_def in _mysql_user_channels_cols:
        checked += 1
        try:
            cursor = await conn.cursor()
            try:
                await cursor.execute(
                    "SELECT COUNT(*) FROM information_schema.columns "
                    "WHERE TABLE_SCHEMA = DATABASE() "
                    "AND TABLE_NAME = 'user_channels' "
                    "AND COLUMN_NAME = %s",
                    (col_name,),
                )
                row = await cursor.fetchone()
                exists = row and row[0] > 0
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass

            if exists:
                skipped += 1
                continue

            await conn.execute(
                _safe_add_column_sql("user_channels", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ MySQL: أُضيف عمود {col_name} "
                    "(user_channels — Soft Delete)"
                )
        except Exception as e:
            if logger:
                logger.warning(
                    f"⚠️ MySQL migration user_channels.{col_name}: {e}"
                )

    _mysql_banned_words_cols = [
        ("added_by", "BIGINT DEFAULT 0"),
    ]
    for col_name, col_def in _mysql_banned_words_cols:
        checked += 1
        try:
            cursor = await conn.cursor()
            try:
                await cursor.execute(
                    "SELECT COUNT(*) FROM information_schema.columns "
                    "WHERE TABLE_SCHEMA = DATABASE() "
                    "AND TABLE_NAME = 'banned_words' "
                    "AND COLUMN_NAME = %s",
                    (col_name,),
                )
                row = await cursor.fetchone()
                exists = row and row[0] > 0
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass

            if exists:
                skipped += 1
                continue

            await conn.execute(
                _safe_add_column_sql("banned_words", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ MySQL: أُضيف عمود {col_name} (banned_words) "
                    f"— BW-MIG-1"
                )
        except Exception as e:
            if logger:
                logger.warning(
                    f"⚠️ MySQL migration banned_words.{col_name}: {e}"
                )

    _mysql_auto_replies_cols = [
        ("added_by", "BIGINT DEFAULT 0"),
    ]
    for col_name, col_def in _mysql_auto_replies_cols:
        checked += 1
        try:
            cursor = await conn.cursor()
            try:
                await cursor.execute(
                    "SELECT COUNT(*) FROM information_schema.columns "
                    "WHERE TABLE_SCHEMA = DATABASE() "
                    "AND TABLE_NAME = 'auto_replies' "
                    "AND COLUMN_NAME = %s",
                    (col_name,),
                )
                row = await cursor.fetchone()
                exists = row and row[0] > 0
            finally:
                try:
                    await cursor.close()
                except Exception:
                    pass

            if exists:
                skipped += 1
                continue

            await conn.execute(
                _safe_add_column_sql("auto_replies", col_name, col_def)
                )
            added += 1
            if logger:
                logger.info(
                    f"✅ MySQL: أُضيف عمود {col_name} (auto_replies) "
                    f"— BW-MIG-2"
                )
        except Exception as e:
            if logger:
                logger.warning(
                    f"⚠️ MySQL migration auto_replies.{col_name}: {e}"
                )

    if logger and checked:
        logger.debug(
            f"📊 MySQL migration: فُحص {checked}، "
            f"أُضيف {added}، موجود مسبقاً {skipped}"
        )
    return added


# =====================================================================
# Fast-path: schema_version
# =====================================================================

async def _get_current_schema_version_postgres(conn):
    try:
        row = await conn.fetchrow(
            "SELECT MAX(version) AS v FROM schema_version"
        )
        if row and row["v"] is not None:
            return int(row["v"])
    except Exception:
        pass
    return 0


async def _get_current_schema_version_sqlite(conn):
    try:
        cursor = await conn.execute(
            "SELECT MAX(version) FROM schema_version"
        )
        try:
            row = await cursor.fetchone()
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
        if row and row[0] is not None:
            return int(row[0])
    except Exception:
        pass
    return 0


async def _get_current_schema_version_mysql(conn):
    try:
        cursor = await conn.cursor()
        try:
            await cursor.execute("SELECT MAX(version) FROM schema_version")
            row = await cursor.fetchone()
            if row and row[0] is not None:
                return int(row[0])
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
    except Exception:
        pass
    return 0


def _warn_if_schema_ahead(current: int, logger):
    if current > CURRENT_SCHEMA_VERSION and logger:
        logger.error(
            f"🚨🚨 DB schema v{current} > code v{CURRENT_SCHEMA_VERSION} — "
            f"تم اكتشاف rollback deployment! بعض الأعمدة/الجداول قد لا "
            f"تكون مفهومة للكود الحالي. يُنصح بالترقية فوراً أو إيقاف الكتابة."
        )


# =====================================================================
# التنظيف التلقائي للبيانات القديمة
# =====================================================================

async def _cleanup_stale_links_sqlite(conn, logger):
    cleaned_links = 0
    cleaned_anon = 0
    try:
        cursor = await conn.execute(
            "DELETE FROM user_groups_link WHERE user_id < 0"
        )
        try:
            cleaned_links = cursor.rowcount or 0
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
        await conn.commit()
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ SQLite cleanup user_groups_link: {e}")

    try:
        placeholders = ",".join(["?"] * len(CLEANUP_ANONYMOUS_BOT_IDS))
        cursor = await conn.execute(
            "DELETE FROM anonymous_admins "
            "WHERE anonymous_id IN ({})".format(placeholders),
            CLEANUP_ANONYMOUS_BOT_IDS,
        )
        try:
            cleaned_anon = cursor.rowcount or 0
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
        await conn.commit()
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ SQLite cleanup anonymous_admins: {e}")

    if logger and (cleaned_links or cleaned_anon):
        logger.info(
            f"🧹 SQLite cleanup: {cleaned_links} صف سالب من user_groups_link، "
            f"{cleaned_anon} صف بوت نظام من anonymous_admins"
        )
    return cleaned_links + cleaned_anon


async def _cleanup_stale_links_postgres(conn, logger):
    cleaned_links = 0
    cleaned_anon = 0
    try:
        cleaned_links = await conn.fetchval(
            "WITH d AS ("
            "  DELETE FROM user_groups_link WHERE user_id < 0 "
            "  RETURNING 1"
            ") SELECT COUNT(*) FROM d"
        )
        cleaned_links = int(cleaned_links or 0)
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ PG cleanup user_groups_link: {e}")

    try:
        cleaned_anon = await conn.fetchval(
            "WITH d AS ("
            "  DELETE FROM anonymous_admins "
            "  WHERE anonymous_id = ANY($1::bigint[]) "
            "  RETURNING 1"
            ") SELECT COUNT(*) FROM d",
            list(CLEANUP_ANONYMOUS_BOT_IDS),
        )
        cleaned_anon = int(cleaned_anon or 0)
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ PG cleanup anonymous_admins: {e}")

    if logger and (cleaned_links or cleaned_anon):
        logger.info(
            f"🧹 PG cleanup: {cleaned_links} صف سالب من user_groups_link، "
            f"{cleaned_anon} صف بوت نظام من anonymous_admins"
        )
    return cleaned_links + cleaned_anon


async def _cleanup_stale_links_mysql(conn, logger):
    cleaned_links = 0
    cleaned_anon = 0
    try:
        cursor = await conn.cursor()
        try:
            await cursor.execute(
                "DELETE FROM user_groups_link WHERE user_id < 0"
            )
            cleaned_links = cursor.rowcount or 0
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
        await conn.commit()
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ MySQL cleanup user_groups_link: {e}")

    try:
        cursor = await conn.cursor()
        try:
            placeholders = ",".join(["%s"] * len(CLEANUP_ANONYMOUS_BOT_IDS))
            await cursor.execute(
                "DELETE FROM anonymous_admins "
                "WHERE anonymous_id IN ({})".format(placeholders),
                CLEANUP_ANONYMOUS_BOT_IDS,
            )
            cleaned_anon = cursor.rowcount or 0
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
        await conn.commit()
    except Exception as e:
        if logger:
            logger.debug(f"⚠️ MySQL cleanup anonymous_admins: {e}")

    if logger and (cleaned_links or cleaned_anon):
        logger.info(
            f"🧹 MySQL cleanup: {cleaned_links} صف سالب من user_groups_link، "
            f"{cleaned_anon} صف بوت نظام من anonymous_admins"
        )
    return cleaned_links + cleaned_anon


# =====================================================================
# فحص الفهارس الحرجة
# =====================================================================

async def _verify_critical_indexes_sqlite(conn, logger):
    try:
        placeholders = ",".join(["?"] * len(CRITICAL_INDEX_NAMES))
        cursor = await conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='index' AND name IN ({})".format(placeholders),
            tuple(CRITICAL_INDEX_NAMES),
        )
        try:
            rows = await cursor.fetchall()
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
        existing = {r[0] for r in rows}
        missing = CRITICAL_INDEX_NAMES - existing
        if not missing:
            return 0
        if logger:
            logger.warning(
                f"⚠️ SQLite: {len(missing)} فهرس حرج مفقود — إعادة إنشاء"
            )
        created = 0
        for idx_name in missing:
            if not _is_valid_index_name(idx_name):
                continue
            cols = _get_expected_cols_for_index(idx_name, "sqlite")
            if not cols:
                continue
            try:
                await conn.execute(
                    f"CREATE INDEX IF NOT EXISTS {idx_name} ON {cols}"
                )
                created += 1
                if logger:
                    logger.info(f"✅ SQLite: أُنشئ {idx_name}")
            except Exception as e:
                if logger:
                    logger.warning(f"⚠️ SQLite فشل {idx_name}: {e}")
        return created
    except Exception as e:
        if logger:
            logger.warning(
                f"⚠️ _verify_critical_indexes_sqlite: {e}",
                exc_info=True,
            )
        return 0


async def _verify_critical_indexes_mysql(conn, logger):
    try:
        tables = set()
        for _t, idx_name, _c in COMMON_INDEXES:
            if idx_name in CRITICAL_INDEX_NAMES:
                tables.add(_t)
        if not tables:
            return 0
        existing_pairs = await _fetch_existing_indexes_mysql(
            conn, list(tables)
        )
        existing_names = {idx for _, idx in existing_pairs}
        missing = CRITICAL_INDEX_NAMES - existing_names
        missing = {n for n in missing if n not in MYSQL_SKIP_INDEXES}
        if not missing:
            return 0
        if logger:
            logger.warning(
                f"⚠️ MySQL: {len(missing)} فهرس حرج مفقود — إعادة إنشاء"
            )
        created = 0
        for idx_name in missing:
            if not _is_valid_index_name(idx_name):
                continue
            cols = _get_expected_cols_for_index(idx_name, "mysql")
            if not cols:
                continue
            try:
                await conn.execute(f"CREATE INDEX {idx_name} ON {cols}")
                created += 1
                if logger:
                    logger.info(f"✅ MySQL: أُنشئ {idx_name}")
            except Exception as e:
                err_msg = str(e).lower()
                if (
                    "duplicate" in err_msg
                    or "already exists" in err_msg
                    or "1061" in err_msg
                ):
                    continue
                if logger:
                    logger.warning(f"⚠️ MySQL فشل {idx_name}: {e}")
        return created
    except Exception as e:
        if logger:
            logger.warning(
                f"⚠️ _verify_critical_indexes_mysql: {e}",
                exc_info=True,
            )
        return 0


# =====================================================================
# دوال فحص جماعية
# =====================================================================

async def _fetch_existing_indexes_postgres(conn, index_names):
    if not index_names:
        return set()
    try:
        rows = await conn.fetch(
            "SELECT indexname FROM pg_indexes "
            "WHERE indexname = ANY($1::text[]) "
            "  AND schemaname = ANY(current_schemas(false))",
            list(index_names),
        )
        return {row["indexname"] for row in rows}
    except Exception as e:
        logging.debug(f"_fetch_existing_indexes_postgres: {e}")
        return set()


async def _fetch_existing_indexes_sqlite(conn):
    try:
        cursor = await conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='index' AND name IS NOT NULL"
        )
        try:
            rows = await cursor.fetchall()
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
        return {row[0] for row in rows}
    except Exception as e:
        logging.debug(f"_fetch_existing_indexes_sqlite: {e}")
        return set()


async def _fetch_existing_indexes_mysql(conn, tables):
    if not tables:
        return set()
    try:
        cursor = await conn.cursor()
        placeholders = ",".join(["%s"] * len(tables))
        await cursor.execute(
            "SELECT DISTINCT TABLE_NAME, INDEX_NAME "
            "FROM information_schema.statistics "
            "WHERE TABLE_SCHEMA = DATABASE() "
            f"AND TABLE_NAME IN ({placeholders})",
            tuple(tables),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return {(r[0], r[1]) for r in rows}
    except Exception as e:
        logging.warning(
            f"⚠️ information_schema فشل ({e}) — استخدام SHOW INDEX"
        )
        existing = set()
        for table in tables:
            try:
                cursor = await conn.cursor()
                try:
                    await cursor.execute("SHOW INDEX FROM `{}`".format(_validate_col(table)))
                    rows = await cursor.fetchall()
                    for r in rows:
                        existing.add((table, r[2]))
                finally:
                    try:
                        await cursor.close()
                    except Exception:
                        pass
            except Exception:
                continue
        return existing


# =====================================================================
# فحص تعريفات الفهارس
# =====================================================================

async def _ensure_index_definitions_match_postgres(
    conn, logger,
    in_transaction: bool = False,
):
    checked = 0
    dropped = 0
    missing = 0
    try:
        rows = await conn.fetch(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE indexname = ANY($1::text[]) "
            "  AND schemaname = ANY(current_schemas(false))",
            [name for _, name, _ in COMMON_INDEXES],
        )
        existing = {row["indexname"]: row["indexdef"] for row in rows}
        for _table, idx_name, cols in COMMON_INDEXES:
            if not _is_valid_index_name(idx_name):
                continue
            if _is_advanced_index(cols):
                checked += 1
                continue
            if idx_name not in existing:
                missing += 1
                continue
            actual_def = existing[idx_name]
            m = re.search(
                r"USING\s+\w+\s+\(([^)]+)\)",
                actual_def,
                re.IGNORECASE,
            )
            if not m:
                continue
            actual_cols = _normalize_columns(m.group(1))
            expected_cols = _normalize_columns(
                _parse_expected_columns(cols)
            )
            if actual_cols != expected_cols:
                logger.warning(
                    f"⚠️ PG: {idx_name} تعريف مختلف "
                    f"(فعلي={actual_cols[:60]}, متوقع={expected_cols[:60]}) — يُحذف"
                )
                if await _safe_drop_index_postgres(
                    conn, logger, idx_name,
                    force_non_concurrent=in_transaction,
                ):
                    dropped += 1
            checked += 1
        if logger and dropped > 0:
            logger.info(
                f"🔧 PG: أُعيد بناء {dropped} فهرس — "
                f"فُحص {checked}، مفقود {missing}"
            )
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ _ensure_index_definitions_match_postgres: {e}")


async def _ensure_index_definitions_match_sqlite(conn, logger):
    checked = 0
    dropped = 0
    missing = 0
    try:
        names = [name for _, name, _ in COMMON_INDEXES]
        if not names:
            return
        placeholders = ",".join(["?"] * len(names))
        cursor = await conn.execute(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type='index' AND name IN ({})".format(placeholders),
            tuple(names),
        )
        try:
            rows = await cursor.fetchall()
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
        existing = {r[0]: (r[1] or "") for r in rows}
        for _table, idx_name, cols in COMMON_INDEXES:
            if not _is_valid_index_name(idx_name):
                continue
            if " INCLUDE " in cols.upper():
                checked += 1
                continue
            if idx_name not in existing:
                missing += 1
                continue
            sql_def = existing[idx_name]
            m = re.search(
                r"ON\s+\w+\s*\(([^)]+)\)",
                sql_def,
                re.IGNORECASE,
            )
            if not m:
                continue
            actual_cols = _normalize_columns(m.group(1))
            expected_cols = _normalize_columns(
                _parse_expected_columns(cols)
            )
            if actual_cols != expected_cols:
                logger.warning(f"⚠️ SQLite: {idx_name} تعريف مختلف — يُحذف")
                try:
                    await conn.execute(f"DROP INDEX IF EXISTS {idx_name}")
                    dropped += 1
                except Exception as e:
                    logger.warning(f"⚠️ فشل حذف {idx_name}: {e}")
            checked += 1
        if logger and dropped > 0:
            logger.info(
                f"🔧 SQLite: أُعيد بناء {dropped} فهرس — "
                f"فُحص {checked}، مفقود {missing}"
            )
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ _ensure_index_definitions_match_sqlite: {e}")


async def _ensure_index_definitions_match_mysql(conn, logger):
    checked = 0
    dropped = 0
    missing = 0
    try:
        tables = set(t for t, _, _ in COMMON_INDEXES)
        for table in tables:
            if not _is_valid_index_name(table):
                continue
            try:
                cursor = await conn.cursor()
                try:
                    await cursor.execute("SHOW INDEX FROM `{}`".format(_validate_col(table)))
                    rows = await cursor.fetchall()
                finally:
                    try:
                        await cursor.close()
                    except Exception:
                        pass
            except Exception:
                continue
            by_key = {}
            for r in rows:
                key_name = r[2]
                seq = r[3]
                col_name = r[4]
                by_key.setdefault(key_name, []).append((seq, col_name))
            for _t, idx_name, cols in COMMON_INDEXES:
                if _t != table:
                    continue
                if not _is_valid_index_name(idx_name):
                    continue
                if idx_name in MYSQL_SKIP_INDEXES:
                    continue
                if idx_name not in by_key:
                    missing += 1
                    continue
                sorted_cols = sorted(by_key[idx_name], key=lambda x: x[0])
                actual_cols = _normalize_columns_mysql(
                    ",".join(c for _, c in sorted_cols)
                )
                adapted_cols = _adapt_cols_for_db(cols, "mysql")
                expected_cols = _normalize_columns_mysql(
                    _parse_expected_columns(adapted_cols)
                )
                if actual_cols != expected_cols:
                    logger.warning(
                        f"⚠️ MySQL: {table}.{idx_name} تعريف مختلف — يُحذف"
                    )
                    try:
                        await conn.execute(
                            f"DROP INDEX {idx_name} ON `{table}`"
                        )
                        dropped += 1
                    except Exception as e:
                        logger.warning(f"⚠️ فشل حذف {idx_name}: {e}")
                checked += 1
        if logger and dropped > 0:
            logger.info(
                f"🔧 MySQL: أُعيد بناء {dropped} فهرس — "
                f"فُحص {checked}، مفقود {missing}"
            )
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ _ensure_index_definitions_match_mysql: {e}")


# =====================================================================
# حذف الفهارس القديمة
# =====================================================================

async def _drop_deprecated_indexes_postgres(
    conn, logger,
    force_non_concurrent: bool = False,
):
    if not DEPRECATED_INDEXES:
        return 0
    dropped = 0
    try:
        rows = await conn.fetch(
            "SELECT indexname FROM pg_indexes "
            "WHERE indexname = ANY($1::text[]) "
            "  AND schemaname = ANY(current_schemas(false))",
            DEPRECATED_INDEXES,
        )
        existing = {row["indexname"] for row in rows}
        if not existing:
            if logger:
                logger.debug("🧹 PG: 0 فهرس قديم للحذف")
            return 0
        for idx_name in existing:
            if await _safe_drop_index_postgres(
                conn, logger, idx_name,
                force_non_concurrent=force_non_concurrent,
            ):
                dropped += 1
                if logger:
                    logger.info(f"🧹 PG: حُذف فهرس قديم {idx_name}")
        if dropped > 0:
            logger.info(f"🧹 PG: حُذف إجمالي {dropped} فهرس قديم")
    except Exception as e:
        logger.warning(f"⚠️ _drop_deprecated_indexes_postgres: {e}")
    return dropped


async def _drop_deprecated_indexes_sqlite(conn, logger):
    if not DEPRECATED_INDEXES:
        return 0
    dropped = 0
    try:
        placeholders = ",".join(["?"] * len(DEPRECATED_INDEXES))
        cursor = await conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='index' AND name IN ({})".format(placeholders),
            tuple(DEPRECATED_INDEXES),
        )
        try:
            rows = await cursor.fetchall()
        finally:
            try:
                await cursor.close()
            except Exception:
                pass
        existing = {row[0] for row in rows}
        for idx_name in existing:
            if not _is_valid_index_name(idx_name):
                continue
            try:
                await conn.execute(f"DROP INDEX IF EXISTS {idx_name}")
                dropped += 1
            except Exception as e:
                logger.warning(f"⚠️ SQLite فشل حذف {idx_name}: {e}")
        if dropped > 0:
            logger.info(f"🧹 SQLite: حُذف {dropped} فهرس قديم")
    except Exception as e:
        logger.warning(f"⚠️ _drop_deprecated_indexes_sqlite: {e}")
    return dropped


async def _drop_deprecated_indexes_mysql(conn, logger):
    if not DEPRECATED_INDEXES:
        return 0
    dropped = 0
    try:
        tables = set(t for t, _, _ in COMMON_INDEXES)
        existing = await _fetch_existing_indexes_mysql(conn, tables)
        for table, idx_name in existing:
            if idx_name in DEPRECATED_INDEXES:
                if not _is_valid_index_name(idx_name):
                    continue
                if not _is_valid_index_name(table):
                    continue
                try:
                    await conn.execute(
                        f"DROP INDEX {idx_name} ON `{table}`"
                    )
                    dropped += 1
                except Exception as e:
                    err_msg = str(e).lower()
                    if "1091" not in err_msg and "doesn't exist" not in err_msg:
                        logger.warning(
                            f"⚠️ MySQL فشل حذف {idx_name}: {e}"
                        )
        if dropped > 0:
            logger.info(f"🧹 MySQL: حُذف {dropped} فهرس قديم")
    except Exception as e:
        logger.warning(f"⚠️ _drop_deprecated_indexes_mysql: {e}")
    return dropped


# =====================================================================
# إنشاء الفهارس — عام (SQLite/MySQL)
# =====================================================================

async def _create_indexes_generic(
    conn, logger, db_name: str, fetch_existing_fn, db_type: str
):
    try:
        existing = await fetch_existing_fn(conn)
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ {db_name} فشل جلب الفهارس: {e}")
        return

    to_create = []
    for t, n, c in COMMON_INDEXES:
        if n in existing:
            continue
        adapted = _adapt_cols_for_db(c, db_type)
        if not adapted:
            continue
        to_create.append((t, n, adapted))

    if not to_create:
        if logger:
            logger.info(
                f"✅ {db_name}: 0 فهرس جديد، "
                f"{len(COMMON_INDEXES)} موجود، 0 فشل"
            )
        return

    created = 0
    failed = 0
    failed_names = []
    for _table, idx_name, cols in to_create:
        if not _is_valid_index_name(idx_name):
            failed += 1
            failed_names.append(f"{idx_name}(invalid)")
            continue
        try:
            await conn.execute(
                f"CREATE INDEX IF NOT EXISTS {idx_name} ON {cols}"
            )
            created += 1
        except Exception as e:
            failed += 1
            failed_names.append(idx_name)
            if logger:
                logger.warning(f"⚠️ {db_name} فهرس {idx_name}: {e}")

    skipped = len(COMMON_INDEXES) - len(to_create)
    if logger:
        logger.info(
            f"✅ {db_name}: {created} فهرس جديد، "
            f"{skipped} موجود، {failed} فشل"
        )
    if logger and failed_names:
        logger.warning(
            f"⚠️ {db_name}: فهارس فشلت ({len(failed_names)}): "
            f"{failed_names[:10]}"
        )


async def _create_indexes_sqlite(conn, logger):
    async def _fetch(c):
        return await _fetch_existing_indexes_sqlite(c)
    await _create_indexes_generic(
        conn, logger, "SQLite", _fetch, "sqlite"
    )


# =====================================================================
# إنشاء فهارس PostgreSQL — smart creation
# =====================================================================

async def _create_indexes_postgres(
    conn, logger,
    in_transaction: bool = False,
):
    await _drop_invalid_indexes_postgres(
        conn, logger,
        force_non_concurrent=in_transaction,
    )

    index_names = [idx_name for _, idx_name, _ in COMMON_INDEXES]
    try:
        existing = await _fetch_existing_indexes_postgres(
            conn, index_names
        )
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ PG فشل جلب الفهارس: {e}")
        return

    to_create = [
        (t, n, _adapt_cols_for_db(c, "postgres"))
        for t, n, c in COMMON_INDEXES
        if n not in existing
    ]

    if not to_create:
        if logger:
            logger.info(
                f"✅ PostgreSQL: 0 فهرس جديد، "
                f"{len(COMMON_INDEXES)} موجود، 0 فشل"
            )
        return

    row_cache = {}
    created = 0
    created_cc = 0
    duplicate = 0
    failed = 0
    failed_names = []

    for _table, idx_name, cols in to_create:
        if not cols:
            failed += 1
            failed_names.append(f"{idx_name}(no-cols)")
            continue
        result = await _create_index_postgres_smart(
            conn, logger, idx_name, cols, row_cache,
            force_non_concurrent=in_transaction,
        )
        if result == "created":
            created += 1
        elif result == "created_cc":
            created += 1
            created_cc += 1
        elif result == "duplicate":
            duplicate += 1
        else:
            failed += 1
            failed_names.append(idx_name)

    skipped = len(COMMON_INDEXES) - len(to_create) + duplicate
    if logger:
        logger.info(
            f"✅ PostgreSQL: {created} فهرس جديد "
            f"({created_cc} بـ CONCURRENTLY)، "
            f"{skipped} موجود، {failed} فشل"
        )
    if logger and failed_names:
        logger.warning(
            f"⚠️ PostgreSQL: فهارس فشلت ({len(failed_names)}): "
            f"{failed_names[:10]}"
        )


async def _create_indexes_mysql(conn, logger):
    tables = set(t for t, _, _ in COMMON_INDEXES)
    try:
        existing = await _fetch_existing_indexes_mysql(conn, tables)
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ MySQL فشل جلب الفهارس: {e}")
        return

    created = 0
    skipped = 0
    failed = 0
    failed_names = []
    for table, idx_name, cols in COMMON_INDEXES:
        if idx_name in MYSQL_SKIP_INDEXES:
            skipped += 1
            continue
        if (table, idx_name) in existing:
            skipped += 1
            continue
        if not _is_valid_index_name(idx_name):
            failed += 1
            failed_names.append(f"{idx_name}(invalid)")
            continue
        adapted = _adapt_cols_for_db(cols, "mysql")
        if not adapted:
            failed += 1
            failed_names.append(f"{idx_name}(no-adapt)")
            continue
        try:
            await conn.execute(
                f"CREATE INDEX {idx_name} ON {adapted}"
            )
            created += 1
        except Exception as e:
            err_msg = str(e).lower()
            if (
                "duplicate" in err_msg
                or "already exists" in err_msg
                or "1061" in err_msg
            ):
                skipped += 1
            else:
                failed += 1
                failed_names.append(idx_name)
                if logger:
                    logger.warning(f"⚠️ MySQL فهرس {idx_name}: {e}")

    if logger:
        logger.info(
            f"✅ MySQL: {created} فهرس جديد، "
            f"{skipped} موجود، {failed} فشل"
        )
    if logger and failed_names:
        logger.warning(
            f"⚠️ MySQL: فهارس فشلت ({len(failed_names)}): "
            f"{failed_names[:10]}"
        )


# =====================================================================
# 1. جداول SQLite
# =====================================================================

async def create_tables_sqlite(conn, logger, TimeUtils):
    # Durable idempotency mapping for retried Telegram purchase callbacks.
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS invoice_requests (
            request_id TEXT PRIMARY KEY,
            invoice_number TEXT NOT NULL UNIQUE,
            created_at TEXT
        )
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS invoice_checkout_claims (
            invoice_number TEXT PRIMARY KEY,
            query_id TEXT NOT NULL,
            claimed_at TEXT NOT NULL
        )
    """)
    current = await _get_current_schema_version_sqlite(conn)
    if current >= CURRENT_SCHEMA_VERSION:
        _warn_if_schema_ahead(current, logger)

        do_heavy = await _should_run_startup_maintenance(
            conn, "sqlite", logger,
        )

        await _ensure_auto_blocked_table_sqlite(conn, logger)

        if do_heavy:
            if logger:
                logger.info(
                    "🔍 SQLite: بدء فحوصات الإقلاع الشاملة"
                )
            await _migrate_missing_columns_sqlite(conn, logger)
            await _drop_deprecated_indexes_sqlite(conn, logger)
            await _ensure_index_definitions_match_sqlite(conn, logger)
            await _verify_critical_indexes_sqlite(conn, logger)
            await _ensure_all_indexes_exist_sqlite(conn, logger)
            await _cleanup_stale_links_sqlite(conn, logger)
            await _cleanup_old_admin_logs_sqlite(conn, logger)
            await _run_maintenance_sqlite(conn, logger)
            await _mark_startup_maintenance_done(
                conn, "sqlite", logger,
            )
            if logger:
                logger.info(
                    "✅ SQLite: اكتملت الفحوصات الشاملة — "
                    "لن تُعاد لمدة 6 ساعات"
                )
        else:
            if logger:
                logger.info(
                    "⚡ SQLite: فحوصات الإقلاع حديثة — "
                    "تخطي الفحوصات الثقيلة"
                )

        if logger:
            logger.info(
                f"✅ SQLite: schema v{current} — جاهز للعمل"
            )
        return

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL,
            description TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            language TEXT DEFAULT 'ar',
            auto_publish INTEGER DEFAULT 1,
            auto_recycle INTEGER DEFAULT 1,
            banned INTEGER DEFAULT 0,
            trial_used INTEGER DEFAULT 0,
            subscription_end TEXT,
            referral_code TEXT UNIQUE,
            created_at TEXT,
            updated_at TEXT,
            active_channel INTEGER
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            channel_id INTEGER,
            channel_name TEXT,
            banned INTEGER DEFAULT 0,
            created_at TEXT,
            removed_at TEXT DEFAULT NULL,
            removal_reason TEXT DEFAULT NULL,
            UNIQUE(user_id, channel_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_db_id INTEGER,
            text TEXT,
            text_hash TEXT DEFAULT '',
            media_type TEXT,
            media_file_id TEXT,
            published INTEGER DEFAULT 0,
            fail_count INTEGER DEFAULT 0,
            created_at TEXT,
            published_at TEXT,
            FOREIGN KEY (channel_db_id) REFERENCES user_channels(id)
                ON DELETE CASCADE
        )
    """)
    try:
        await conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_posts_unique
            ON posts(
                channel_db_id,
                text_hash,
                COALESCE(media_type, ''),
                COALESCE(media_file_id, '')
            )
        """)
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ SQLite idx_posts_unique: {e}")

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS schedule (
            channel_db_id INTEGER PRIMARY KEY,
            schedule_type TEXT DEFAULT 'interval_minutes',
            interval_minutes INTEGER DEFAULT 12,
            interval_hours INTEGER DEFAULT 0,
            interval_days INTEGER DEFAULT 0,
            days_of_week TEXT DEFAULT '[]',
            specific_dates TEXT DEFAULT '[]',
            publish_time TEXT DEFAULT '00:00',
            cron_expression TEXT,
            next_publish_date TEXT,
            FOREIGN KEY (channel_db_id) REFERENCES user_channels(id)
                ON DELETE CASCADE
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS last_publish (
            channel_db_id INTEGER PRIMARY KEY,
            last_publish_time TEXT,
            FOREIGN KEY (channel_db_id) REFERENCES user_channels(id)
                ON DELETE CASCADE
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS bot_groups (
            chat_id INTEGER PRIMARY KEY,
            chat_name TEXT,
            username TEXT,
            added_by INTEGER,
            added_at TEXT,
            updated_at TEXT,
            banned INTEGER DEFAULT 0,
            log_channel_id INTEGER DEFAULT NULL
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_locks (
            chat_id INTEGER PRIMARY KEY,
            locked INTEGER DEFAULT 0,
            locked_at TEXT,
            locked_by INTEGER
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_groups_link (
            user_id INTEGER,
            chat_id INTEGER,
            PRIMARY KEY (user_id, chat_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS group_admins (
            chat_id INTEGER,
            user_id INTEGER,
            PRIMARY KEY (chat_id, user_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS hidden_owner_groups (
            chat_id INTEGER,
            owner_id INTEGER,
            is_hidden INTEGER DEFAULT 1,
            PRIMARY KEY (chat_id, owner_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS hidden_admins (
            chat_id INTEGER,
            admin_id INTEGER,
            added_by INTEGER,
            added_at TEXT,
            PRIMARY KEY (chat_id, admin_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS anonymous_admins (
            chat_id INTEGER NOT NULL,
            anonymous_id INTEGER NOT NULL,
            added_by INTEGER,
            user_id INTEGER,
            added_at TEXT,
            PRIMARY KEY (chat_id, anonymous_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS group_security (
            chat_id INTEGER PRIMARY KEY,
            delete_links INTEGER DEFAULT 0,
            mentions INTEGER DEFAULT 0,
            slow_mode INTEGER DEFAULT 0,
            slow_mode_seconds INTEGER DEFAULT 5,
            welcome_enabled INTEGER DEFAULT 0,
            welcome_text TEXT DEFAULT '',
            goodbye_enabled INTEGER DEFAULT 0,
            goodbye_text TEXT DEFAULT '',
            delete_banned_words INTEGER DEFAULT 0,
            auto_penalty TEXT DEFAULT 'none',
            auto_mute_duration INTEGER DEFAULT 3600,
            delete_videos INTEGER DEFAULT 0,
            delete_audio INTEGER DEFAULT 0,
            delete_animation INTEGER DEFAULT 0,
            delete_service INTEGER DEFAULT 0,
            delete_documents INTEGER DEFAULT 0,
            delete_stickers INTEGER DEFAULT 0,
            delete_forwarded INTEGER DEFAULT 0,
            delete_polls INTEGER DEFAULT 0,
            delete_games INTEGER DEFAULT 0,
            delete_voice INTEGER DEFAULT 0,
            delete_video_note INTEGER DEFAULT 0,
            delete_photos INTEGER DEFAULT 0,
            delete_penalty TEXT DEFAULT 'none',
            delete_penalty_duration INTEGER DEFAULT 0,
            delete_penalty_messages INTEGER DEFAULT 0,
            antiflood_enabled INTEGER DEFAULT 0,
            antiflood_messages INTEGER DEFAULT 5,
            antiflood_seconds INTEGER DEFAULT 10,
            antiflood_penalty TEXT DEFAULT 'mute',
            antiflood_penalty_duration INTEGER DEFAULT 3600,
            max_warnings INTEGER DEFAULT 3,
            warn_penalty TEXT DEFAULT 'ban',
            warn_penalty_duration INTEGER DEFAULT 3600,
            warn_enabled INTEGER DEFAULT 0,
            max_message_length INTEGER DEFAULT 0,
            night_mode_enabled INTEGER DEFAULT 0,
            night_mode_start TEXT DEFAULT '23:00',
            night_mode_end TEXT DEFAULT '06:00',
            night_mode_action TEXT DEFAULT 'mute',
            night_mode_action_duration INTEGER DEFAULT 3600,
            nsfw_enabled INTEGER DEFAULT 0,
            nsfw_threshold REAL DEFAULT 0.7,
            nsfw_filter INTEGER DEFAULT 0,
            auto_approve_join INTEGER DEFAULT 0,
            auto_reject_join INTEGER DEFAULT 0,
            mute_default_duration INTEGER DEFAULT 3600,
            ban_default_duration INTEGER DEFAULT 0,
            warn_default_duration INTEGER DEFAULT 0,
            restrict_default_duration INTEGER DEFAULT 1800,
            enable_timed_penalties INTEGER DEFAULT 1,
            auto_remove_penalties INTEGER DEFAULT 1,
            violation_strikes INTEGER DEFAULT 3,
            violation_duration INTEGER DEFAULT 60,
            violation_penalty TEXT DEFAULT 'mute',
                violation_penalty_explicit INTEGER DEFAULT 0,
            violation_penalty_duration INTEGER DEFAULT 3600,
            delete_at_channel INTEGER DEFAULT 0,
            delete_tg_scheme INTEGER DEFAULT 1,
            delete_button_links INTEGER DEFAULT 1,
            delete_emails INTEGER DEFAULT 0,
            delete_protected_any INTEGER DEFAULT 0,
            delete_postbot_pattern INTEGER DEFAULT 0,
            delete_protected_forward INTEGER DEFAULT 0,
            delete_spam_score INTEGER DEFAULT 1
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS banned_words (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            word TEXT,
            chat_id INTEGER,
            added_by INTEGER DEFAULT 0,
            added_at TEXT,
            UNIQUE(word, chat_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS auto_replies (
            chat_id INTEGER,
            keyword TEXT,
            reply TEXT,
            reply_type TEXT DEFAULT 'text',
            reply_media_id TEXT,
            reply_buttons TEXT,
            created_at TEXT,
            is_active INTEGER DEFAULT 1,
            usage_count INTEGER DEFAULT 0,
            added_by INTEGER DEFAULT 0,
            PRIMARY KEY (chat_id, keyword)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS auto_reply_settings (
            chat_id INTEGER PRIMARY KEY,
            enabled INTEGER DEFAULT 0,
            only_admins INTEGER DEFAULT 0,
            ignore_bots INTEGER DEFAULT 1,
            updated_at TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS support_tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT,
            message TEXT,
            media_type TEXT,
            media_file_id TEXT,
            ticket_number INTEGER,
            status TEXT DEFAULT 'pending',
            created_at TEXT,
            replied INTEGER DEFAULT 0
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS bot_admins (
            user_id INTEGER PRIMARY KEY,
            added_by INTEGER,
            added_at TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS bot_addition_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            chat_title TEXT,
            chat_type TEXT,
            chat_username TEXT,
            added_by_id INTEGER NOT NULL,
            added_by_name TEXT,
            added_by_username TEXT,
            bot_status TEXT,
            added_at TEXT NOT NULL
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    for key, value in DEFAULT_SETTINGS:
        try:
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO NOTHING",
                (key, value),
            )
        except Exception as e:
            if logger:
                logger.warning(f"⚠️ SQLite settings '{key}': {e}")

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS referrals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referrer_id INTEGER,
            referred_id INTEGER,
            created_at TEXT,
            UNIQUE(referrer_id, referred_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS referral_rewards (
            user_id INTEGER PRIMARY KEY,
            referral_count INTEGER DEFAULT 0,
            total_reward_days INTEGER DEFAULT 0,
            claimed_reward_days INTEGER DEFAULT 0,
            last_referral_date TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_reminder_settings (
            user_id INTEGER PRIMARY KEY,
            subscription_reminder INTEGER DEFAULT 1,
            daily_stats_reminder INTEGER DEFAULT 0,
            weekly_report INTEGER DEFAULT 1,
            reminder_days_before INTEGER DEFAULT 3,
            last_daily_sent TEXT,
            last_weekly_sent TEXT,
            last_subscription_sent TEXT,
            last_reminder_sent TEXT,
            notification_lang TEXT DEFAULT 'ar'
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_translation (
            user_id INTEGER PRIMARY KEY,
            lang TEXT DEFAULT 'off'
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS contests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            creator_id INTEGER,
            title TEXT,
            description TEXT,
            prize TEXT,
            end_date TEXT,
            status TEXT DEFAULT 'active',
            winner_id INTEGER,
            created_at TEXT,
            contest_type TEXT DEFAULT 'raffle',
            question TEXT DEFAULT '',
            correct_answer TEXT DEFAULT ''
        )
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS contest_participants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            contest_id INTEGER,
            answer TEXT,
            joined_at TEXT,
            UNIQUE(user_id, contest_id)
        )
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS contest_winners (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contest_id INTEGER,
            winner_id INTEGER,
            announced_at TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS admin_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            admin_id INTEGER,
            action TEXT,
            target_id INTEGER,
            reason TEXT,
            created_at TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_warnings (
            user_id INTEGER,
            chat_id INTEGER,
            warnings INTEGER DEFAULT 0,
            PRIMARY KEY (user_id, chat_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_violations (
            user_id INTEGER,
            chat_id INTEGER,
            violation_count INTEGER DEFAULT 0,
            counter_version BIGINT DEFAULT 0,
            penalty_cycle_claimed BIGINT DEFAULT NULL,
            last_violation_time TEXT,
            PRIMARY KEY (user_id, chat_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS group_rules (
            chat_id INTEGER PRIMARY KEY,
            rules_text TEXT,
            updated_by INTEGER,
            updated_at TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_messages (
            user_id INTEGER,
            chat_id INTEGER,
            message_time TEXT,
            PRIMARY KEY (user_id, chat_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS scheduled_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            text TEXT,
            publish_time TEXT,
            fail_count INTEGER DEFAULT 0
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS sentiment_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            chat_id INTEGER,
            text_encrypted BLOB,
            sentiment TEXT,
            score REAL,
            created_at TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE,
            description TEXT,
            price INTEGER,
            currency TEXT DEFAULT 'XTR',
            duration_days INTEGER,
            max_channels INTEGER,
            max_posts INTEGER,
            features TEXT CHECK(features IS NULL OR json_valid(features)),
            is_active INTEGER DEFAULT 1,
            is_gift INTEGER DEFAULT 0,
            created_at TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            plan_id INTEGER,
            status TEXT DEFAULT 'active',
            start_date TEXT,
            end_date TEXT,
            auto_renew INTEGER DEFAULT 0,
            provider TEXT DEFAULT 'xtr',
            provider_subscription_id TEXT,
            created_at TEXT,
            updated_at TEXT,
            FOREIGN KEY (user_id) REFERENCES users(user_id)
                ON DELETE CASCADE,
            FOREIGN KEY (plan_id) REFERENCES plans(id)
                ON DELETE RESTRICT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS invoices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            number TEXT UNIQUE,
            user_id INTEGER,
            plan_id INTEGER,
            amount INTEGER,
            currency TEXT DEFAULT 'XTR',
            status TEXT DEFAULT 'pending',
            provider TEXT DEFAULT 'xtr',
            provider_payment_id TEXT,
            paid_at TEXT,
            created_at TEXT,
            duration_days INTEGER,
            FOREIGN KEY (user_id) REFERENCES users(user_id)
                ON DELETE CASCADE,
            FOREIGN KEY (plan_id) REFERENCES plans(id)
                ON DELETE RESTRICT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS payment_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            provider TEXT DEFAULT 'xtr',
            event_type TEXT,
            data TEXT,
            created_at TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_penalties (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            chat_id INTEGER,
            penalty_type TEXT,
            duration INTEGER,
            start_time TEXT,
            end_time TEXT,
            reason TEXT,
            issued_by INTEGER,
            status TEXT DEFAULT 'active',
            created_at TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS violation_penalties (
            chat_id INTEGER NOT NULL,
            violation_type TEXT NOT NULL,
            penalty_type TEXT NOT NULL DEFAULT 'mute',
            duration_seconds INTEGER DEFAULT 3600,
            PRIMARY KEY (chat_id, violation_type)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS gift_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE,
            plan_id INTEGER,
            creator_id INTEGER,
            used_by INTEGER,
            used_at TEXT,
            created_at TEXT,
            invoice_number VARCHAR(128),
            duration_days INTEGER,
            FOREIGN KEY (plan_id) REFERENCES plans(id)
                ON DELETE RESTRICT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_points (
            user_id INTEGER PRIMARY KEY,
            points INTEGER DEFAULT 0,
            last_updated TEXT,
            FOREIGN KEY (user_id) REFERENCES users(user_id)
                ON DELETE CASCADE
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS penalty_archive (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            chat_id INTEGER,
            penalty_type TEXT,
            duration INTEGER,
            start_time TEXT,
            end_time TEXT,
            reason TEXT,
            issued_by INTEGER,
            status TEXT,
            created_at TEXT,
            archived_at TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS auto_blocked_sources (
            source_id INTEGER PRIMARY KEY,
            source_type TEXT DEFAULT 'channel',
            source_name TEXT DEFAULT '',
            first_seen TEXT,
            last_seen TEXT,
            hit_count INTEGER DEFAULT 1,
            reason TEXT DEFAULT 'auto_detected',
            auto_added INTEGER DEFAULT 1,
            created_at TEXT
        )
    """)

    await _ensure_auto_blocked_table_sqlite(conn, logger)

    await _migrate_missing_columns_sqlite(conn, logger)
    await _drop_deprecated_indexes_sqlite(conn, logger)
    await _ensure_index_definitions_match_sqlite(conn, logger)
    await _create_indexes_sqlite(conn, logger)
    await _cleanup_stale_links_sqlite(conn, logger)
    await _cleanup_old_admin_logs_sqlite(conn, logger)

    try:
        await conn.execute(
            "INSERT INTO schema_version "
            "(version, applied_at, description) "
            "VALUES (?, ?, ?) ON CONFLICT(version) DO NOTHING",
            (CURRENT_SCHEMA_VERSION, _safe_now_iso(TimeUtils),
             "v7.9.16-fix-hypertable-serial-restore"),
        )
        await conn.commit()
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ schema_version SQLite: {e}")

    await _mark_startup_maintenance_done(conn, "sqlite", logger)

    if logger:
        logger.info(
            "✅ تم إنشاء جميع جداول SQLite مع الفهارس المحسنة "
            "(v7.9.16 — FIX-HYPERTABLE-SERIAL-RESTORE)"
        )


# =====================================================================
# 2. جداول PostgreSQL
# =====================================================================

async def create_tables_postgres(
    conn, logger, TimeUtils,
    in_transaction: bool = False,
):
    # Durable idempotency mapping for retried Telegram purchase callbacks.
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS invoice_requests (
            request_id VARCHAR(128) PRIMARY KEY,
            invoice_number TEXT NOT NULL UNIQUE,
            created_at TIMESTAMP
        )
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS invoice_checkout_claims (
            invoice_number VARCHAR(128) PRIMARY KEY,
            query_id VARCHAR(255) NOT NULL,
            claimed_at TIMESTAMP NOT NULL
        )
    """)
    # 🆕 v7.9.15 FIX-BROKEN-HYPERTABLES: إصلاح الجداول المشوّهة أولاً
    # 🆕 v7.9.16: الآن يستعيد SERIAL تلقائياً بعد التحويل
    if not in_transaction:
        try:
            await _dehypertable_if_needed_postgres(conn, logger)
        except Exception as _dht_e:
            if logger:
                logger.debug(f"dehypertable check: {_dht_e}")

    current = await _get_current_schema_version_postgres(conn)
    if current >= CURRENT_SCHEMA_VERSION:
        _warn_if_schema_ahead(current, logger)

        do_heavy = await _should_run_startup_maintenance(
            conn, "postgres", logger,
        )

        await _ensure_auto_blocked_table_postgres(conn, logger)

        # 🆕 v9.7.34-PG-KEY-REPAIR: إصلاح قيود المفاتيح المفقودة (كل إقلاع)
        await _repair_missing_key_constraints_postgres(conn, logger)

        if do_heavy:
            if logger:
                logger.info(
                    "🔍 PG: بدء فحوصات الإقلاع الشاملة "
                    "(توفير ~140 استعلام في الإقلاعات المتكررة)"
                )
                if in_transaction:
                    logger.info(
                        "⚙️ FIX-C10: CONCURRENTLY سيُعطَّل "
                        "(نحن داخل transaction)"
                    )

            await _run_combined_index_checks_postgres(
                conn, logger,
                in_transaction=in_transaction,
            )

            await _migrate_missing_columns_postgres(conn, logger)
            await _cleanup_stale_links_postgres(conn, logger)
            await _cleanup_old_admin_logs_postgres(conn, logger)
            await _tune_autovacuum_postgres(conn, logger)
            await _quick_analyze_postgres(conn, logger)

            await _run_maintenance_postgres(
                conn, logger,
                in_transaction=in_transaction,
            )

            await _mark_startup_maintenance_done(
                conn, "postgres", logger,
            )

            if logger:
                logger.info(
                    "✅ PG: اكتملت الفحوصات الشاملة — "
                    "لن تُعاد لمدة 6 ساعات"
                )
        else:
            if logger:
                logger.info(
                    "⚡ PG: فحوصات الإقلاع حديثة — تخطي الفحوصات الثقيلة "
                    "(~140 استعلام مُوفَّر)"
                )

        if logger:
            logger.info(
                f"✅ PG: schema v{current} — جاهز للعمل"
            )
        return

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TIMESTAMP NOT NULL,
            description TEXT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id BIGINT PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            language TEXT DEFAULT 'ar',
            auto_publish INTEGER DEFAULT 1,
            auto_recycle INTEGER DEFAULT 1,
            banned INTEGER DEFAULT 0,
            trial_used INTEGER DEFAULT 0,
            subscription_end TIMESTAMP,
            referral_code TEXT UNIQUE,
            created_at TIMESTAMP,
            updated_at TIMESTAMP,
            active_channel INTEGER
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_channels (
            id SERIAL PRIMARY KEY,
            user_id BIGINT,
            channel_id BIGINT,
            channel_name TEXT,
            banned INTEGER DEFAULT 0,
            created_at TIMESTAMP,
            removed_at TIMESTAMP DEFAULT NULL,
            removal_reason TEXT DEFAULT NULL,
            UNIQUE(user_id, channel_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS posts (
            id SERIAL PRIMARY KEY,
            channel_db_id INTEGER,
            text TEXT,
            text_hash TEXT DEFAULT '',
            media_type TEXT,
            media_file_id TEXT,
            published INTEGER DEFAULT 0,
            fail_count INTEGER DEFAULT 0,
            created_at TIMESTAMP,
            published_at TIMESTAMP,
            FOREIGN KEY (channel_db_id) REFERENCES user_channels(id)
                ON DELETE CASCADE
        )
    """)
    try:
        await conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_posts_unique
            ON posts(
                channel_db_id,
                text_hash,
                COALESCE(media_type, ''),
                COALESCE(media_file_id, '')
            )
        """)
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ PG idx_posts_unique: {e}")

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS schedule (
            channel_db_id INTEGER PRIMARY KEY,
            schedule_type TEXT DEFAULT 'interval_minutes',
            interval_minutes INTEGER DEFAULT 12,
            interval_hours INTEGER DEFAULT 0,
            interval_days INTEGER DEFAULT 0,
            days_of_week TEXT DEFAULT '[]',
            specific_dates TEXT DEFAULT '[]',
            publish_time TEXT DEFAULT '00:00',
            cron_expression TEXT,
            next_publish_date TIMESTAMP,
            FOREIGN KEY (channel_db_id) REFERENCES user_channels(id)
                ON DELETE CASCADE
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS last_publish (
            channel_db_id INTEGER PRIMARY KEY,
            last_publish_time TIMESTAMP,
            FOREIGN KEY (channel_db_id) REFERENCES user_channels(id)
                ON DELETE CASCADE
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS bot_groups (
            chat_id BIGINT PRIMARY KEY,
            chat_name TEXT,
            username TEXT,
            added_by BIGINT,
            added_at TIMESTAMP,
            updated_at TIMESTAMP,
            banned INTEGER DEFAULT 0,
            log_channel_id BIGINT DEFAULT NULL
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_locks (
            chat_id BIGINT PRIMARY KEY,
            locked INTEGER DEFAULT 0,
            locked_at TIMESTAMP,
            locked_by BIGINT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_groups_link (
            user_id BIGINT,
            chat_id BIGINT,
            PRIMARY KEY (user_id, chat_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS group_admins (
            chat_id BIGINT,
            user_id BIGINT,
            PRIMARY KEY (chat_id, user_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS hidden_owner_groups (
            chat_id BIGINT,
            owner_id BIGINT,
            is_hidden INTEGER DEFAULT 1,
            PRIMARY KEY (chat_id, owner_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS hidden_admins (
            chat_id BIGINT,
            admin_id BIGINT,
            added_by BIGINT,
            added_at TIMESTAMP,
            PRIMARY KEY (chat_id, admin_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS anonymous_admins (
            chat_id BIGINT NOT NULL,
            anonymous_id BIGINT NOT NULL,
            added_by BIGINT,
            user_id BIGINT,
            added_at TIMESTAMP,
            PRIMARY KEY (chat_id, anonymous_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS group_security (
            chat_id BIGINT PRIMARY KEY,
            delete_links INTEGER DEFAULT 0,
            mentions INTEGER DEFAULT 0,
            slow_mode INTEGER DEFAULT 0,
            slow_mode_seconds INTEGER DEFAULT 5,
            welcome_enabled INTEGER DEFAULT 0,
            welcome_text TEXT DEFAULT '',
            goodbye_enabled INTEGER DEFAULT 0,
            goodbye_text TEXT DEFAULT '',
            delete_banned_words INTEGER DEFAULT 0,
            auto_penalty TEXT DEFAULT 'none',
            auto_mute_duration INTEGER DEFAULT 3600,
            delete_videos INTEGER DEFAULT 0,
            delete_audio INTEGER DEFAULT 0,
            delete_animation INTEGER DEFAULT 0,
            delete_service INTEGER DEFAULT 0,
            delete_documents INTEGER DEFAULT 0,
            delete_stickers INTEGER DEFAULT 0,
            delete_forwarded INTEGER DEFAULT 0,
            delete_polls INTEGER DEFAULT 0,
            delete_games INTEGER DEFAULT 0,
            delete_voice INTEGER DEFAULT 0,
            delete_video_note INTEGER DEFAULT 0,
            delete_photos INTEGER DEFAULT 0,
            delete_penalty TEXT DEFAULT 'none',
            delete_penalty_duration INTEGER DEFAULT 0,
            delete_penalty_messages INTEGER DEFAULT 0,
            antiflood_enabled INTEGER DEFAULT 0,
            antiflood_messages INTEGER DEFAULT 5,
            antiflood_seconds INTEGER DEFAULT 10,
            antiflood_penalty TEXT DEFAULT 'mute',
            antiflood_penalty_duration INTEGER DEFAULT 3600,
            max_warnings INTEGER DEFAULT 3,
            warn_penalty TEXT DEFAULT 'ban',
            warn_penalty_duration INTEGER DEFAULT 3600,
            warn_enabled INTEGER DEFAULT 0,
            max_message_length INTEGER DEFAULT 0,
            night_mode_enabled INTEGER DEFAULT 0,
            night_mode_start TEXT DEFAULT '23:00',
            night_mode_end TEXT DEFAULT '06:00',
            night_mode_action TEXT DEFAULT 'mute',
            night_mode_action_duration INTEGER DEFAULT 3600,
            nsfw_enabled INTEGER DEFAULT 0,
            nsfw_threshold REAL DEFAULT 0.7,
            nsfw_filter INTEGER DEFAULT 0,
            auto_approve_join INTEGER DEFAULT 0,
            auto_reject_join INTEGER DEFAULT 0,
            mute_default_duration INTEGER DEFAULT 3600,
            ban_default_duration INTEGER DEFAULT 0,
            warn_default_duration INTEGER DEFAULT 0,
            restrict_default_duration INTEGER DEFAULT 1800,
            enable_timed_penalties INTEGER DEFAULT 1,
            auto_remove_penalties INTEGER DEFAULT 1,
            violation_strikes INTEGER DEFAULT 3,
            violation_duration INTEGER DEFAULT 60,
            violation_penalty TEXT DEFAULT 'mute',
                violation_penalty_explicit INTEGER DEFAULT 0,
            violation_penalty_duration INTEGER DEFAULT 3600,
            delete_at_channel INTEGER DEFAULT 0,
            delete_tg_scheme INTEGER DEFAULT 1,
            delete_button_links INTEGER DEFAULT 1,
            delete_emails INTEGER DEFAULT 0,
            delete_protected_any INTEGER DEFAULT 0,
            delete_postbot_pattern INTEGER DEFAULT 0,
            delete_protected_forward INTEGER DEFAULT 0,
            delete_spam_score INTEGER DEFAULT 1
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS banned_words (
            id SERIAL PRIMARY KEY,
            word TEXT,
            chat_id BIGINT,
            added_by BIGINT DEFAULT 0,
            added_at TIMESTAMP,
            UNIQUE(word, chat_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS auto_replies (
            chat_id BIGINT,
            keyword TEXT,
            reply TEXT,
            reply_type TEXT DEFAULT 'text',
            reply_media_id TEXT,
            reply_buttons TEXT,
            created_at TIMESTAMP,
            is_active INTEGER DEFAULT 1,
            usage_count INTEGER DEFAULT 0,
            added_by BIGINT DEFAULT 0,
            PRIMARY KEY (chat_id, keyword)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS auto_reply_settings (
            chat_id BIGINT PRIMARY KEY,
            enabled INTEGER DEFAULT 0,
            only_admins INTEGER DEFAULT 0,
            ignore_bots INTEGER DEFAULT 1,
            updated_at TIMESTAMP
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS support_tickets (
            id SERIAL PRIMARY KEY,
            user_id BIGINT,
            username TEXT,
            message TEXT,
            media_type TEXT,
            media_file_id TEXT,
            ticket_number INTEGER,
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMP,
            replied INTEGER DEFAULT 0
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS bot_admins (
            user_id BIGINT PRIMARY KEY,
            added_by BIGINT,
            added_at TIMESTAMP
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS bot_addition_log (
            id BIGSERIAL PRIMARY KEY,
            chat_id BIGINT NOT NULL,
            chat_title TEXT,
            chat_type TEXT,
            chat_username TEXT,
            added_by_id BIGINT NOT NULL,
            added_by_name TEXT,
            added_by_username TEXT,
            bot_status TEXT,
            added_at TIMESTAMP NOT NULL
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    for key, value in DEFAULT_SETTINGS:
        try:
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES ($1, $2) "
                "ON CONFLICT (key) DO NOTHING",
                key, value,
            )
        except Exception as e:
            if logger:
                logger.warning(f"⚠️ PG settings '{key}': {e}")

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS referrals (
            id SERIAL PRIMARY KEY,
            referrer_id BIGINT,
            referred_id BIGINT,
            created_at TIMESTAMP,
            UNIQUE(referrer_id, referred_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS referral_rewards (
            user_id BIGINT PRIMARY KEY,
            referral_count INTEGER DEFAULT 0,
            total_reward_days INTEGER DEFAULT 0,
            claimed_reward_days INTEGER DEFAULT 0,
            last_referral_date TIMESTAMP
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_reminder_settings (
            user_id BIGINT PRIMARY KEY,
            subscription_reminder INTEGER DEFAULT 1,
            daily_stats_reminder INTEGER DEFAULT 0,
            weekly_report INTEGER DEFAULT 1,
            reminder_days_before INTEGER DEFAULT 3,
            last_daily_sent TIMESTAMP,
            last_weekly_sent TIMESTAMP,
            last_subscription_sent TIMESTAMP,
            last_reminder_sent TIMESTAMP,
            notification_lang TEXT DEFAULT 'ar'
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_translation (
            user_id BIGINT PRIMARY KEY,
            lang TEXT DEFAULT 'off'
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS contests (
            id SERIAL PRIMARY KEY,
            creator_id BIGINT,
            title TEXT,
            description TEXT,
            prize TEXT,
            end_date TIMESTAMP,
            status TEXT DEFAULT 'active',
            winner_id BIGINT,
            created_at TIMESTAMP,
            contest_type TEXT DEFAULT 'raffle',
            question TEXT DEFAULT '',
            correct_answer TEXT DEFAULT ''
        )
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS contest_participants (
            id SERIAL PRIMARY KEY,
            user_id BIGINT,
            contest_id INTEGER,
            answer TEXT,
            joined_at TIMESTAMP,
            UNIQUE(user_id, contest_id)
        )
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS contest_winners (
            id SERIAL PRIMARY KEY,
            contest_id INTEGER,
            winner_id BIGINT,
            announced_at TIMESTAMP
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS admin_logs (
            id SERIAL PRIMARY KEY,
            chat_id BIGINT,
            admin_id BIGINT,
            action TEXT,
            target_id BIGINT,
            reason TEXT,
            created_at TIMESTAMP
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_warnings (
            user_id BIGINT,
            chat_id BIGINT,
            warnings INTEGER DEFAULT 0,
            PRIMARY KEY (user_id, chat_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_violations (
            user_id BIGINT,
            chat_id BIGINT,
            violation_count INTEGER DEFAULT 0,
            counter_version BIGINT DEFAULT 0,
            penalty_cycle_claimed BIGINT DEFAULT NULL,
            last_violation_time TIMESTAMP,
            PRIMARY KEY (user_id, chat_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS group_rules (
            chat_id BIGINT PRIMARY KEY,
            rules_text TEXT,
            updated_by BIGINT,
            updated_at TIMESTAMP
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_messages (
            user_id BIGINT,
            chat_id BIGINT,
            message_time TIMESTAMP,
            PRIMARY KEY (user_id, chat_id)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS scheduled_posts (
            id SERIAL PRIMARY KEY,
            chat_id BIGINT,
            text TEXT,
            publish_time TIMESTAMP,
            fail_count INTEGER DEFAULT 0
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS sentiment_history (
            id SERIAL PRIMARY KEY,
            user_id BIGINT,
            chat_id BIGINT,
            text_encrypted BYTEA,
            sentiment TEXT,
            score REAL,
            created_at TIMESTAMP
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS plans (
            id SERIAL PRIMARY KEY,
            name TEXT UNIQUE,
            description TEXT,
            price INTEGER,
            currency TEXT DEFAULT 'XTR',
            duration_days INTEGER,
            max_channels INTEGER,
            max_posts INTEGER,
            features TEXT CHECK (
                features IS NULL
                OR features = ''
                OR features ~ '^\\s*[\\{\\[]'
            ),
            is_active INTEGER DEFAULT 1,
            is_gift INTEGER DEFAULT 0,
            created_at TIMESTAMP
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            id SERIAL PRIMARY KEY,
            user_id BIGINT,
            plan_id INTEGER,
            status TEXT DEFAULT 'active',
            start_date TIMESTAMP,
            end_date TIMESTAMP,
            auto_renew INTEGER DEFAULT 0,
            provider TEXT DEFAULT 'xtr',
            provider_subscription_id TEXT,
            created_at TIMESTAMP,
            updated_at TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id)
                ON DELETE CASCADE,
            FOREIGN KEY (plan_id) REFERENCES plans(id)
                ON DELETE RESTRICT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS invoices (
            id SERIAL PRIMARY KEY,
            number TEXT UNIQUE,
            user_id BIGINT,
            plan_id INTEGER,
            amount INTEGER,
            currency TEXT DEFAULT 'XTR',
            status TEXT DEFAULT 'pending',
            provider TEXT DEFAULT 'xtr',
            provider_payment_id TEXT,
            paid_at TIMESTAMP,
            created_at TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id)
                ON DELETE CASCADE,
            FOREIGN KEY (plan_id) REFERENCES plans(id)
                ON DELETE RESTRICT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS payment_logs (
            id SERIAL PRIMARY KEY,
            user_id BIGINT,
            provider TEXT DEFAULT 'xtr',
            event_type TEXT,
            data TEXT,
            created_at TIMESTAMP
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_penalties (
            id SERIAL PRIMARY KEY,
            user_id BIGINT,
            chat_id BIGINT,
            penalty_type TEXT,
            duration INTEGER,
            start_time TIMESTAMP,
            end_time TIMESTAMP,
            reason TEXT,
            issued_by BIGINT,
            status TEXT DEFAULT 'active',
            created_at TIMESTAMP
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS violation_penalties (
            chat_id BIGINT NOT NULL,
            violation_type TEXT NOT NULL,
            penalty_type TEXT NOT NULL DEFAULT 'mute',
            duration_seconds INTEGER DEFAULT 3600,
            PRIMARY KEY (chat_id, violation_type)
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS gift_codes (
            id SERIAL PRIMARY KEY,
            code TEXT UNIQUE,
            plan_id INTEGER,
            creator_id BIGINT,
            used_by BIGINT,
            used_at TIMESTAMP,
            created_at TIMESTAMP,
            FOREIGN KEY (plan_id) REFERENCES plans(id)
                ON DELETE RESTRICT
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS user_points (
            user_id BIGINT PRIMARY KEY,
            points INTEGER DEFAULT 0,
            last_updated TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id)
                ON DELETE CASCADE
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS penalty_archive (
            id SERIAL PRIMARY KEY,
            user_id BIGINT,
            chat_id BIGINT,
            penalty_type TEXT,
            duration INTEGER,
            start_time TIMESTAMP,
            end_time TIMESTAMP,
            reason TEXT,
            issued_by BIGINT,
            status TEXT,
            created_at TIMESTAMP,
            archived_at TIMESTAMP
        )
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS auto_blocked_sources (
            source_id BIGINT PRIMARY KEY,
            source_type VARCHAR(20) DEFAULT 'channel',
            source_name VARCHAR(255) DEFAULT '',
            first_seen TIMESTAMP DEFAULT NOW(),
            last_seen TIMESTAMP DEFAULT NOW(),
            hit_count INTEGER DEFAULT 1,
            reason VARCHAR(100) DEFAULT 'auto_detected',
            auto_added BOOLEAN DEFAULT TRUE,
            created_at TIMESTAMP DEFAULT NOW()
        )
    """)

    await _ensure_auto_blocked_table_postgres(conn, logger)

    # 🆕 v9.7.34-PG-KEY-REPAIR: إصلاح قيود المفاتيح المفقودة (كل إقلاع)
    await _repair_missing_key_constraints_postgres(conn, logger)

    await _migrate_missing_columns_postgres(conn, logger)
    await _drop_deprecated_indexes_postgres(
        conn, logger,
        force_non_concurrent=in_transaction,
    )
    await _ensure_index_definitions_match_postgres(
        conn, logger,
        in_transaction=in_transaction,
    )
    await _create_indexes_postgres(
        conn, logger,
        in_transaction=in_transaction,
    )
    await _cleanup_stale_links_postgres(conn, logger)
    await _cleanup_old_admin_logs_postgres(conn, logger)
    await _tune_autovacuum_postgres(conn, logger)
    await _quick_analyze_postgres(conn, logger)

    await _run_maintenance_postgres(
        conn, logger,
        in_transaction=in_transaction,
    )

    try:
        await conn.execute(
            "INSERT INTO schema_version "
            "(version, applied_at, description) "
            "VALUES ($1, $2, $3) ON CONFLICT (version) DO NOTHING",
            CURRENT_SCHEMA_VERSION,
            _safe_now_dt(TimeUtils),
            "v7.9.16-fix-hypertable-serial-restore",
        )
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ schema_version PG: {e}")

    await _mark_startup_maintenance_done(conn, "postgres", logger)

    if logger:
        logger.info(
            "✅ تم إنشاء جميع جداول PostgreSQL مع الفهارس المحسنة "
            "(v7.9.16 — FIX-HYPERTABLE-SERIAL-RESTORE)"
        )


# =====================================================================
# 3. جداول MySQL
# =====================================================================

async def create_tables_mysql(conn, logger, TimeUtils):
    # Durable idempotency mapping for retried Telegram purchase callbacks.
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS invoice_requests (
            request_id VARCHAR(128) PRIMARY KEY,
            invoice_number VARCHAR(50) NOT NULL UNIQUE,
            created_at DATETIME
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS invoice_checkout_claims (
            invoice_number VARCHAR(50) PRIMARY KEY,
            query_id VARCHAR(255) NOT NULL,
            claimed_at DATETIME NOT NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """)
    current = await _get_current_schema_version_mysql(conn)
    if current >= CURRENT_SCHEMA_VERSION:
        _warn_if_schema_ahead(current, logger)

        do_heavy = await _should_run_startup_maintenance(
            conn, "mysql", logger,
        )

        await _ensure_auto_blocked_table_mysql(conn, logger)

        if do_heavy:
            if logger:
                logger.info("🔍 MySQL: بدء فحوصات الإقلاع الشاملة")
            await _migrate_missing_columns_mysql(conn, logger)
            await _verify_critical_indexes_mysql(conn, logger)
            await _ensure_all_indexes_exist_mysql(conn, logger)
            await _ensure_index_definitions_match_mysql(conn, logger)
            await _drop_deprecated_indexes_mysql(conn, logger)
            await _cleanup_stale_links_mysql(conn, logger)
            await _cleanup_old_admin_logs_mysql(conn, logger)
            await _run_maintenance_mysql(conn, logger)
            await _mark_startup_maintenance_done(
                conn, "mysql", logger,
            )
            if logger:
                logger.info(
                    "✅ MySQL: اكتملت الفحوصات الشاملة — "
                    "لن تُعاد لمدة 6 ساعات"
                )
        else:
            if logger:
                logger.info(
                    "⚡ MySQL: فحوصات الإقلاع حديثة — "
                    "تخطي الفحوصات الثقيلة"
                )

        if logger:
            logger.info(f"✅ MySQL: schema v{current} — جاهز للعمل")
        return

    await conn.execute("SET FOREIGN_KEY_CHECKS=0")
    try:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS schema_version (
                version INT PRIMARY KEY,
                applied_at DATETIME NOT NULL,
                description TEXT
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                language VARCHAR(10) DEFAULT 'ar',
                auto_publish TINYINT(1) DEFAULT 1,
                auto_recycle TINYINT(1) DEFAULT 1,
                banned TINYINT(1) DEFAULT 0,
                trial_used TINYINT(1) DEFAULT 0,
                subscription_end DATETIME,
                referral_code VARCHAR(255) UNIQUE,
                created_at DATETIME,
                updated_at DATETIME,
                active_channel INT
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_channels (
                id INT PRIMARY KEY AUTO_INCREMENT,
                user_id BIGINT,
                channel_id BIGINT,
                channel_name VARCHAR(255),
                banned TINYINT(1) DEFAULT 0,
                created_at DATETIME,
                removed_at DATETIME DEFAULT NULL,
                removal_reason VARCHAR(50) DEFAULT NULL,
                UNIQUE KEY (user_id, channel_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS posts (
                id INT PRIMARY KEY AUTO_INCREMENT,
                channel_db_id INT,
                text TEXT NOT NULL,
                text_hash CHAR(64) DEFAULT '',
                media_type VARCHAR(50),
                media_file_id VARCHAR(255),
                published TINYINT(1) DEFAULT 0,
                fail_count INT DEFAULT 0,
                created_at DATETIME,
                published_at DATETIME,
                FOREIGN KEY (channel_db_id)
                    REFERENCES user_channels(id)
                    ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        try:
            await conn.execute("""
                CREATE UNIQUE INDEX idx_posts_unique
                ON posts(
                    channel_db_id,
                    text_hash,
                    (COALESCE(media_type, '')),
                    (COALESCE(media_file_id, ''))
                )
            """)
        except Exception as e:
            err_msg = str(e).lower()
            if (
                "duplicate" not in err_msg
                and "1061" not in err_msg
                and "already exists" not in err_msg
            ):
                if logger:
                    logger.warning(f"⚠️ MySQL idx_posts_unique: {e}")

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS schedule (
                channel_db_id INT PRIMARY KEY,
                schedule_type VARCHAR(50) DEFAULT 'interval_minutes',
                interval_minutes INT DEFAULT 12,
                interval_hours INT DEFAULT 0,
                interval_days INT DEFAULT 0,
                days_of_week TEXT,
                specific_dates TEXT,
                publish_time VARCHAR(10) DEFAULT '00:00',
                cron_expression TEXT,
                next_publish_date DATETIME,
                FOREIGN KEY (channel_db_id)
                    REFERENCES user_channels(id)
                    ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS last_publish (
                channel_db_id INT PRIMARY KEY,
                last_publish_time DATETIME,
                FOREIGN KEY (channel_db_id)
                    REFERENCES user_channels(id)
                    ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_groups (
                chat_id BIGINT PRIMARY KEY,
                chat_name VARCHAR(255),
                username VARCHAR(255),
                added_by BIGINT,
                added_at DATETIME,
                updated_at DATETIME,
                banned TINYINT(1) DEFAULT 0,
                log_channel_id BIGINT DEFAULT NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_locks (
                chat_id BIGINT PRIMARY KEY,
                locked TINYINT(1) DEFAULT 0,
                locked_at DATETIME,
                locked_by BIGINT
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_groups_link (
                user_id BIGINT,
                chat_id BIGINT,
                PRIMARY KEY (user_id, chat_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS group_admins (
                chat_id BIGINT,
                user_id BIGINT,
                PRIMARY KEY (chat_id, user_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS hidden_owner_groups (
                chat_id BIGINT,
                owner_id BIGINT,
                is_hidden TINYINT(1) DEFAULT 1,
                PRIMARY KEY (chat_id, owner_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS hidden_admins (
                chat_id BIGINT,
                admin_id BIGINT,
                added_by BIGINT,
                added_at DATETIME,
                PRIMARY KEY (chat_id, admin_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS anonymous_admins (
                chat_id BIGINT NOT NULL,
                anonymous_id BIGINT NOT NULL,
                added_by BIGINT,
                user_id BIGINT,
                added_at DATETIME,
                PRIMARY KEY (chat_id, anonymous_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS group_security (
                chat_id BIGINT PRIMARY KEY,
                delete_links TINYINT(1) DEFAULT 0,
                mentions TINYINT(1) DEFAULT 0,
                slow_mode TINYINT(1) DEFAULT 0,
                slow_mode_seconds INT DEFAULT 5,
                welcome_enabled TINYINT(1) DEFAULT 0,
                welcome_text VARCHAR(2000) DEFAULT '',
                goodbye_enabled TINYINT(1) DEFAULT 0,
                goodbye_text VARCHAR(2000) DEFAULT '',
                delete_banned_words TINYINT(1) DEFAULT 0,
                auto_penalty VARCHAR(50) DEFAULT 'none',
                auto_mute_duration INT DEFAULT 3600,
                delete_videos TINYINT(1) DEFAULT 0,
                delete_audio TINYINT(1) DEFAULT 0,
                delete_animation TINYINT(1) DEFAULT 0,
                delete_service TINYINT(1) DEFAULT 0,
                delete_documents TINYINT(1) DEFAULT 0,
                delete_stickers TINYINT(1) DEFAULT 0,
                delete_forwarded TINYINT(1) DEFAULT 0,
                delete_polls TINYINT(1) DEFAULT 0,
                delete_games TINYINT(1) DEFAULT 0,
                delete_voice TINYINT(1) DEFAULT 0,
                delete_video_note TINYINT(1) DEFAULT 0,
                delete_photos TINYINT(1) DEFAULT 0,
                delete_penalty VARCHAR(50) DEFAULT 'none',
                delete_penalty_duration INT DEFAULT 0,
                delete_penalty_messages INT DEFAULT 0,
                antiflood_enabled TINYINT(1) DEFAULT 0,
                antiflood_messages INT DEFAULT 5,
                antiflood_seconds INT DEFAULT 10,
                antiflood_penalty VARCHAR(50) DEFAULT 'mute',
                antiflood_penalty_duration INT DEFAULT 3600,
                max_warnings INT DEFAULT 3,
                warn_penalty VARCHAR(50) DEFAULT 'ban',
                warn_penalty_duration INT DEFAULT 3600,
                warn_enabled TINYINT(1) DEFAULT 0,
                max_message_length INT DEFAULT 0,
                night_mode_enabled TINYINT(1) DEFAULT 0,
                night_mode_start VARCHAR(10) DEFAULT '23:00',
                night_mode_end VARCHAR(10) DEFAULT '06:00',
                night_mode_action VARCHAR(50) DEFAULT 'mute',
                night_mode_action_duration INT DEFAULT 3600,
                nsfw_enabled TINYINT(1) DEFAULT 0,
                nsfw_threshold FLOAT DEFAULT 0.7,
                nsfw_filter TINYINT(1) DEFAULT 0,
                auto_approve_join TINYINT(1) DEFAULT 0,
                auto_reject_join TINYINT(1) DEFAULT 0,
                mute_default_duration INT DEFAULT 3600,
                ban_default_duration INT DEFAULT 0,
                warn_default_duration INT DEFAULT 0,
                restrict_default_duration INT DEFAULT 1800,
                enable_timed_penalties TINYINT(1) DEFAULT 1,
                auto_remove_penalties TINYINT(1) DEFAULT 1,
                violation_strikes INT DEFAULT 3,
                violation_duration INT DEFAULT 60,
                violation_penalty VARCHAR(50) DEFAULT 'mute',
                violation_penalty_explicit TINYINT(1) DEFAULT 0,
                violation_penalty_duration INT DEFAULT 3600,
                delete_at_channel TINYINT(1) DEFAULT 0,
                delete_tg_scheme TINYINT(1) DEFAULT 1,
                delete_button_links TINYINT(1) DEFAULT 1,
                delete_emails TINYINT(1) DEFAULT 0,
                delete_protected_any TINYINT(1) DEFAULT 0,
                delete_postbot_pattern TINYINT(1) DEFAULT 0,
                delete_protected_forward TINYINT(1) DEFAULT 0,
                delete_spam_score TINYINT(1) DEFAULT 1
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS banned_words (
                id INT PRIMARY KEY AUTO_INCREMENT,
                word VARCHAR(255),
                chat_id BIGINT,
                added_by BIGINT DEFAULT 0,
                added_at DATETIME,
                UNIQUE KEY (word, chat_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS auto_replies (
                chat_id BIGINT,
                keyword VARCHAR(255),
                reply TEXT,
                reply_type VARCHAR(50) DEFAULT 'text',
                reply_media_id TEXT,
                reply_buttons TEXT,
                created_at DATETIME,
                is_active TINYINT(1) DEFAULT 1,
                usage_count INT DEFAULT 0,
                added_by BIGINT DEFAULT 0,
                PRIMARY KEY (chat_id, keyword)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS auto_reply_settings (
                chat_id BIGINT PRIMARY KEY,
                enabled TINYINT(1) DEFAULT 0,
                only_admins TINYINT(1) DEFAULT 0,
                ignore_bots TINYINT(1) DEFAULT 1,
                updated_at DATETIME
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS support_tickets (
                id INT PRIMARY KEY AUTO_INCREMENT,
                user_id BIGINT,
                username VARCHAR(255),
                message TEXT,
                media_type VARCHAR(50),
                media_file_id TEXT,
                ticket_number INT,
                status VARCHAR(50) DEFAULT 'pending',
                created_at DATETIME,
                replied TINYINT(1) DEFAULT 0
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_admins (
                user_id BIGINT PRIMARY KEY,
                added_by BIGINT,
                added_at DATETIME
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_addition_log (
                id BIGINT PRIMARY KEY AUTO_INCREMENT,
                chat_id BIGINT NOT NULL,
                chat_title VARCHAR(255),
                chat_type VARCHAR(50),
                chat_username VARCHAR(255),
                added_by_id BIGINT NOT NULL,
                added_by_name VARCHAR(255),
                added_by_username VARCHAR(255),
                bot_status VARCHAR(50),
                added_at DATETIME NOT NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                `key` VARCHAR(255) PRIMARY KEY,
                `value` TEXT
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        for key, value in DEFAULT_SETTINGS:
            try:
                await conn.execute(
                    "INSERT IGNORE INTO settings (`key`, `value`) "
                    "VALUES (%s, %s)",
                    (key, value),
                )
            except Exception as e:
                if logger:
                    logger.warning(f"⚠️ MySQL settings '{key}': {e}")

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS referrals (
                id INT PRIMARY KEY AUTO_INCREMENT,
                referrer_id BIGINT,
                referred_id BIGINT,
                created_at DATETIME,
                UNIQUE KEY (referrer_id, referred_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS referral_rewards (
                user_id BIGINT PRIMARY KEY,
                referral_count INT DEFAULT 0,
                total_reward_days INT DEFAULT 0,
                claimed_reward_days INT DEFAULT 0,
                last_referral_date DATETIME
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_reminder_settings (
                user_id BIGINT PRIMARY KEY,
                subscription_reminder TINYINT(1) DEFAULT 1,
                daily_stats_reminder TINYINT(1) DEFAULT 0,
                weekly_report TINYINT(1) DEFAULT 1,
                reminder_days_before INT DEFAULT 3,
                last_daily_sent DATETIME,
                last_weekly_sent DATETIME,
                last_subscription_sent DATETIME,
                last_reminder_sent DATETIME,
                notification_lang VARCHAR(10) DEFAULT 'ar'
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_translation (
                user_id BIGINT PRIMARY KEY,
                lang VARCHAR(10) DEFAULT 'off'
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS contests (
                id INT PRIMARY KEY AUTO_INCREMENT,
                creator_id BIGINT,
                title VARCHAR(255),
                description TEXT,
                prize VARCHAR(255),
                end_date DATETIME,
                status VARCHAR(50) DEFAULT 'active',
                winner_id BIGINT,
                created_at DATETIME,
                contest_type VARCHAR(50) DEFAULT 'raffle',
                question TEXT,
                correct_answer TEXT
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS contest_participants (
                id INT PRIMARY KEY AUTO_INCREMENT,
                user_id BIGINT,
                contest_id INT,
                answer TEXT,
                joined_at DATETIME,
                UNIQUE KEY (user_id, contest_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS contest_winners (
                id INT PRIMARY KEY AUTO_INCREMENT,
                contest_id INT,
                winner_id BIGINT,
                announced_at DATETIME
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS admin_logs (
                id INT PRIMARY KEY AUTO_INCREMENT,
                chat_id BIGINT,
                admin_id BIGINT,
                action VARCHAR(255),
                target_id BIGINT,
                reason TEXT,
                created_at DATETIME
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_warnings (
                user_id BIGINT,
                chat_id BIGINT,
                warnings INT DEFAULT 0,
                PRIMARY KEY (user_id, chat_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_violations (
                user_id BIGINT,
                chat_id BIGINT,
                violation_count INT DEFAULT 0,
                counter_version BIGINT DEFAULT 0,
                penalty_cycle_claimed BIGINT DEFAULT NULL,
                last_violation_time DATETIME,
                PRIMARY KEY (user_id, chat_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS group_rules (
                chat_id BIGINT PRIMARY KEY,
                rules_text TEXT,
                updated_by BIGINT,
                updated_at DATETIME
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_messages (
                user_id BIGINT,
                chat_id BIGINT,
                message_time DATETIME,
                PRIMARY KEY (user_id, chat_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS scheduled_posts (
                id INT PRIMARY KEY AUTO_INCREMENT,
                chat_id BIGINT,
                text TEXT,
                publish_time DATETIME,
                fail_count INT DEFAULT 0
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS sentiment_history (
                id INT PRIMARY KEY AUTO_INCREMENT,
                user_id BIGINT,
                chat_id BIGINT,
                text_encrypted BLOB,
                sentiment VARCHAR(50),
                score FLOAT,
                created_at DATETIME
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS plans (
                id INT PRIMARY KEY AUTO_INCREMENT,
                name VARCHAR(100) UNIQUE,
                description TEXT,
                price INT,
                currency VARCHAR(10) DEFAULT 'XTR',
                duration_days INT,
                max_channels INT,
                max_posts INT,
                features TEXT,
                is_active TINYINT(1) DEFAULT 1,
                is_gift TINYINT(1) DEFAULT 0,
                created_at DATETIME
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                id INT PRIMARY KEY AUTO_INCREMENT,
                user_id BIGINT,
                plan_id INT,
                status VARCHAR(50) DEFAULT 'active',
                start_date DATETIME,
                end_date DATETIME,
                auto_renew TINYINT(1) DEFAULT 0,
                provider VARCHAR(50) DEFAULT 'xtr',
                provider_subscription_id VARCHAR(255),
                created_at DATETIME,
                updated_at DATETIME,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
                    ON DELETE CASCADE,
                FOREIGN KEY (plan_id) REFERENCES plans(id)
                    ON DELETE RESTRICT
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS invoices (
                id INT PRIMARY KEY AUTO_INCREMENT,
                number VARCHAR(50) UNIQUE,
                user_id BIGINT,
                plan_id INT,
                amount INT,
                currency VARCHAR(10) DEFAULT 'XTR',
                status VARCHAR(50) DEFAULT 'pending',
                provider VARCHAR(50) DEFAULT 'xtr',
                provider_payment_id VARCHAR(255),
                paid_at DATETIME,
                created_at DATETIME,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
                    ON DELETE CASCADE,
                FOREIGN KEY (plan_id) REFERENCES plans(id)
                    ON DELETE RESTRICT
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS payment_logs (
                id INT PRIMARY KEY AUTO_INCREMENT,
                user_id BIGINT,
                provider VARCHAR(50) DEFAULT 'xtr',
                event_type VARCHAR(100),
                data TEXT,
                created_at DATETIME
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_penalties (
                id INT PRIMARY KEY AUTO_INCREMENT,
                user_id BIGINT,
                chat_id BIGINT,
                penalty_type VARCHAR(50),
                duration INT,
                start_time DATETIME,
                end_time DATETIME,
                reason TEXT,
                issued_by BIGINT,
                status VARCHAR(50) DEFAULT 'active',
                created_at DATETIME
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS violation_penalties (
                chat_id BIGINT NOT NULL,
                violation_type VARCHAR(50) NOT NULL,
                penalty_type VARCHAR(50) NOT NULL DEFAULT 'mute',
                duration_seconds INT DEFAULT 3600,
                PRIMARY KEY (chat_id, violation_type)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS gift_codes (
                id INT PRIMARY KEY AUTO_INCREMENT,
                code VARCHAR(50) UNIQUE,
                plan_id INT,
                creator_id BIGINT,
                used_by BIGINT,
                used_at DATETIME,
                created_at DATETIME,
                FOREIGN KEY (plan_id) REFERENCES plans(id)
                    ON DELETE RESTRICT
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_points (
                user_id BIGINT PRIMARY KEY,
                points INT DEFAULT 0,
                last_updated DATETIME,
                FOREIGN KEY (user_id) REFERENCES users(user_id)
                    ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS penalty_archive (
                id INT PRIMARY KEY AUTO_INCREMENT,
                user_id BIGINT,
                chat_id BIGINT,
                penalty_type VARCHAR(50),
                duration INT,
                start_time DATETIME,
                end_time DATETIME,
                reason TEXT,
                issued_by BIGINT,
                status VARCHAR(50),
                created_at DATETIME,
                archived_at DATETIME
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS auto_blocked_sources (
                source_id BIGINT PRIMARY KEY,
                source_type VARCHAR(20) DEFAULT 'channel',
                source_name VARCHAR(255) DEFAULT '',
                first_seen DATETIME DEFAULT CURRENT_TIMESTAMP,
                last_seen DATETIME DEFAULT CURRENT_TIMESTAMP,
                hit_count INT DEFAULT 1,
                reason VARCHAR(100) DEFAULT 'auto_detected',
                auto_added TINYINT(1) DEFAULT 1,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        await _ensure_auto_blocked_table_mysql(conn, logger)

        await _migrate_missing_columns_mysql(conn, logger)
        await _drop_deprecated_indexes_mysql(conn, logger)
        await _ensure_index_definitions_match_mysql(conn, logger)
        await _create_indexes_mysql(conn, logger)
        await _cleanup_stale_links_mysql(conn, logger)
        await _cleanup_old_admin_logs_mysql(conn, logger)
        await _run_maintenance_mysql(conn, logger)

        try:
            await conn.execute(
                "INSERT IGNORE INTO schema_version "
                "(version, applied_at, description) "
                "VALUES (%s, %s, %s)",
                (
                    CURRENT_SCHEMA_VERSION,
                    _safe_now_iso(TimeUtils),
                    "v7.9.16-fix-hypertable-serial-restore",
                ),
            )
        except Exception as e:
            if logger:
                logger.warning(f"⚠️ schema_version MySQL: {e}")

        await _mark_startup_maintenance_done(conn, "mysql", logger)

        if logger:
            logger.info(
                "✅ تم إنشاء جميع جداول MySQL مع الفهارس المحسنة "
                "(v7.9.16 — FIX-HYPERTABLE-SERIAL-RESTORE)"
            )

    finally:
        try:
            await conn.execute("SET FOREIGN_KEY_CHECKS=1")
        except Exception as e:
            if logger:
                logger.error(f"❌ فشل إعادة FOREIGN_KEY_CHECKS: {e}")


# =====================================================================
# تصدير
# =====================================================================

__all__ = [
    "__version__",
    "create_tables_sqlite",
    "create_tables_postgres",
    "create_tables_mysql",
    "CURRENT_SCHEMA_VERSION",
    "CLEANUP_ANONYMOUS_BOT_IDS",
    "COMMON_INDEXES",
    "EXPECTED_INDEX_COUNT",
    "CRITICAL_INDEX_NAMES",
    "CRITICAL_SMALL_TABLE_INDEXES",
    "DEPRECATED_INDEXES",
    "DEFAULT_SETTINGS",
    "MAINTENANCE_INTERVAL_SECONDS",
    "MAINTENANCE_TABLES",
    "VACUUM_INTER_TABLE_DELAY_SECONDS",
    "MYSQL_SKIP_INDEXES",
    "ADMIN_LOGS_RETENTION_DAYS",
    "ADMIN_LOGS_MAX_ROWS",
    "REMOVED_CHANNELS_GRACE_DAYS",
    "CONCURRENT_INDEX_MIN_ROWS",
    "SMALL_TABLES_FOR_AGGRESSIVE_AUTOVACUUM",
    "GROWING_TABLES_FOR_MODERATE_AUTOVACUUM",
    "STARTUP_MAINTENANCE_COOLDOWN_SECONDS",
    "_should_run_startup_maintenance",
    "_mark_startup_maintenance_done",
    "_run_combined_index_checks_postgres",
    "_ensure_critical_small_indexes_postgres",
    "_pg_has_active_query_on",
    "_adapt_cols_for_db",
    "_cleanup_old_admin_logs_postgres",
    "_cleanup_old_admin_logs_sqlite",
    "_cleanup_old_admin_logs_mysql",
    "_tune_autovacuum_postgres",
    "_run_maintenance_postgres",
    "_run_maintenance_sqlite",
    "_run_maintenance_mysql",
    "_vacuum_dirty_mvs_postgres",
    "_get_table_row_count_postgres",
    "_create_index_postgres_smart",
    "_safe_drop_index_postgres",
    "_drop_invalid_indexes_postgres",
    "_ensure_auto_blocked_table_postgres",
    "_ensure_auto_blocked_table_sqlite",
    "_ensure_auto_blocked_table_mysql",
    "_BANNED_WORDS_NEW_COLUMNS",
    "_AUTO_REPLIES_NEW_COLUMNS",
    "_get_pg_version_cached",
    "_PG_VERSION_CACHE",
    # 🆕 v7.9.15
    "_dehypertable_if_needed_postgres",
    "_dehypertable_one_postgres",
    "_DEHYPERTABLE_TARGETS",
    "_DEHYPERTABLE_FLAG_KEY",
]


# =====================================================================
# LOAD BEACON — v7.9.16
# =====================================================================

try:
    _beacon_parts = [
        f"🛡️ database_tables.py v{__version__} loaded",
        f"FIX-HYPERTABLE-SERIAL-RESTORE=on (restore SERIAL after dehypertable)",
        f"FIX-BROKEN-HYPERTABLES=on (dehypertable 4 tables)",
        f"FIX-IDX-AR-USAGE=on (removed)",
        f"FIX-REDUNDANT-INDEXES=on (removed 21)",
        "FIX-MV-ANALYZE-1/2/3=✅",
        "FIX-DSS-CREATE delete_spam_score-added=✅",
        f"FIX-TEXT-HASH-DEFAULT text_hash-DEFAULT-''=✅",
        f"FIX-WELCOME-DEFAULTS welcome/goodbye-DEFAULT-''=✅",
        f"FIX-SW-1 escape-sequences-fixed=✅",
        f"FIX-C12a VACUUM_DELAY={VACUUM_INTER_TABLE_DELAY_SECONDS}s",
        f"FIX-C12b CRITICAL_SMALL_INDEXES={len(CRITICAL_SMALL_TABLE_INDEXES)}",
        f"BUG-1..6 all-fixed=✅",
        f"M-1,2,4,5,8 all-fixed=✅",
        f"indexes={len(COMMON_INDEXES)} (was 82, now 60)",
        f"critical={len(CRITICAL_INDEX_NAMES)}",
        f"deprecated={len(DEPRECATED_INDEXES)}",
    ]
    logging.getLogger(__name__).info(" | ".join(_beacon_parts))
except Exception:
    pass
