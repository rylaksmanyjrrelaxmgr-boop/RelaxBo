#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
database_subscriptions.py - وحدة الباقات والاشتراكات والفواتير والإحالات
v7.7.33 — دعم كامل لـ SQLite + PostgreSQL + MySQL
=====================================================================
🆕 v7.7.33 (FIX-U14):
    🔴 FIX-U14: إصلاح الباگ في ensure_dev_subscription — كان يستخدم
        '?' hardcoded بدل {_ph(1)}، فيفشل على PostgreSQL/MySQL
        بـ syntax error (يُبتلع في except: debug).
        الأثر: إصلاح FIX-U13 نفسه لا يعمل على PG → FK violation
        يستمر عند أول تشغيل.
        الإصلاح:
          - استبدال "?": بـ {_ph(1)} (placeholder محمول)
          - رفع مستوى تسجيل الفشل من debug إلى warning
          - تحسين نص رسالة الخطأ لتوضيح الأثر المتوقع

🆕 v7.7.32 (FIX-U13):
    🔴 FIX-U13: ensure_dev_subscription يفشل عند أول تشغيل (FK violation).
        السبب: bot.py يستدعي pre_initialize() قبل register_user().
        ensure_all_dev_subscriptions() تُستدعى داخل bootstrap
        (قبل register_user) → المستخدم غير موجود في users →
        INSERT subscriptions يفشل بـ FK violation.
        الأثر: على أول تشغيل، لا يُنشَأ الاشتراك الدائم.
        الإصلاح: فحص وجود المستخدم قبل INSERT؛ إن لم يوجد →
        تسجيله تلقائياً عبر self.register_user(user_id).

🆕 v7.7.31 (DEV-PERMANENT-SUBSCRIPTION):
    👑 DEV-1: _is_dev_user + _get_dev_ids — كشف المطور/المالك
    👑 DEV-2: has_active_subscription — bypass فوري للمطور (True دائماً)
    👑 DEV-3: has_used_trial — bypass فوري للمطور (False دائماً)
    👑 DEV-4: activate_trial — يرجع -1 للمطور (اشتراكه أطول)
    👑 DEV-5: ensure_dev_subscription(user_id) — دالة جديدة تُنشئ
              اشتراكاً دائماً في DB (100 سنة) للمطور عند أول استدعاء.
              idempotent — لا تُنشئ مرتين.
    👑 DEV-6: ensure_all_dev_subscriptions() — حلقة على كل المطورين.
    👑 DEV-7: expire_expired_subscriptions — استثناء provider='dev_bypass'.

✅ v7.7.30 — إصلاحات ما بعد التدقيق الدقيق:
  1) activate_trial: إزالة default=1 الخطير لـ trial_plan_id
  2) add_referral: تمرير تواريخ كسلاسل نصية لـ MySQL/SQLite
  3) create_subscription: نقل جلب الخطة داخل الـ lock والمعاملة
  4) _refresh_user_subscription_end: توضيح docstring
  5) get_users_for_reminder: توضيح EXTRACT(DAY FROM interval)

✅ v7.7.29 — إصلاحات ما بعد التدقيق:
  1) get_users_for_reminder: HAVING بلا alias — PG كان يفشل
  2) add_referral: نطاق زمني بدل date()
  3) redeem_gift_code: UPDATE ذرّي (WHERE used_by IS NULL)
  4) has_active_subscription: JOIN plans + p.is_active = 1
  5) expire_expired_subscriptions: تُرجع عدد المنتهين

✅ v7.7.0 — إصلاحات حرجة (محفوظة):
  1) activate_trial: فحص ذرّي لـ trial_used
  2) create_gift_code: معاملة جديدة لكل محاولة
  3) activate_trial: -1 عند وجود اشتراك أطول
  4) expire_expired_subscriptions: فلترة المنتهين الآن فقط
  5) create_subscription: توحيد نمط PG
=====================================================================
"""

import os
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Any, Tuple

logger = logging.getLogger(__name__)


# =====================================================================
# 0) كشف نوع قاعدة البيانات
# =====================================================================
_DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
_URL_LOWER = _DATABASE_URL.lower()
USE_POSTGRES = "postgres" in _URL_LOWER
USE_MYSQL = "mysql" in _URL_LOWER or "mariadb" in _URL_LOWER


# =====================================================================
# 0.1) Placeholder Helpers
# =====================================================================
def _ph(n: int = 1) -> str:
    if USE_POSTGRES:
        return f"${n}"
    if USE_MYSQL:
        return "%s"
    return "?"


def _phs(count: int) -> str:
    if USE_POSTGRES:
        return ", ".join(f"${i}" for i in range(1, count + 1))
    if USE_MYSQL:
        return ", ".join(["%s"] * count)
    return ", ".join(["?"] * count)


# =====================================================================
# 1) CONFIG / PATHS (fallback)
# =====================================================================
try:
    from config import CONFIG, PATHS
except ImportError:
    from pathlib import Path as _Path

    class PATHS:
        DB = _Path("data/relax.db")
        BACKUPS = _Path("data/backups")
        DB.parent.mkdir(parents=True, exist_ok=True)
        BACKUPS.mkdir(parents=True, exist_ok=True)

    class CONFIG:
        PRIMARY_OWNER_ID = 0
        DEVELOPER_IDS = ()
        MAX_DAILY_REFERRALS = 10
        MAX_GLOBAL_BANNED_WORDS = 500


# =====================================================================
# 2) user_cache (fallback)
# =====================================================================
try:
    from cache import user_cache
except ImportError:
    class _DummyUserCache:
        async def get(self, user_id): return None
        async def set(self, user_id, data): return None
        async def invalidate(self, user_id=None): return None
        async def clear(self): return None

    user_cache = _DummyUserCache()
    logger.warning("⚠️ cache.py غير متاح — user_cache = Dummy")


# =====================================================================
# 3) TimeUtils
# =====================================================================
_UTC = timezone.utc


class TimeUtils:
    @staticmethod
    def utc_now() -> datetime:
        return datetime.now(_UTC).replace(tzinfo=None)

    @staticmethod
    def mecca_now() -> datetime:
        return TimeUtils.utc_now() + timedelta(hours=3)

    @staticmethod
    def utc_iso() -> str:
        return TimeUtils.utc_now().isoformat()

    @staticmethod
    def sql_iso() -> str:
        return TimeUtils.utc_now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def mecca_to_utc(dt):
        if dt is None: return None
        if dt.tzinfo is not None: dt = dt.replace(tzinfo=None)
        return dt - timedelta(hours=3)

    @staticmethod
    def utc_to_mecca(dt):
        if dt is None: return None
        if dt.tzinfo is not None: dt = dt.replace(tzinfo=None)
        return dt + timedelta(hours=3)

    @staticmethod
    def safe_parse_iso(date_str):
        if date_str is None: return None
        if isinstance(date_str, datetime):
            if date_str.tzinfo is not None:
                return date_str.astimezone(_UTC).replace(tzinfo=None)
            return date_str
        if not isinstance(date_str, str): return None
        if date_str.endswith("+00:00"):
            date_str = date_str[:-6]
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(date_str, fmt)
            except ValueError:
                pass
        try:
            dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                dt = dt.astimezone(_UTC).replace(tzinfo=None)
            return dt
        except (ValueError, TypeError):
            return None


# =====================================================================
# 4) _table_exists
# =====================================================================
async def _table_exists(conn, table: str) -> bool:
    try:
        if USE_POSTGRES:
            row = await conn.fetchval(
                "SELECT 1 FROM information_schema.tables WHERE table_name = $1",
                table,
            )
            return row is not None
        elif USE_MYSQL:
            cursor = await conn.cursor()
            await cursor.execute("SHOW TABLES LIKE %s", (table,))
            row = await cursor.fetchone()
            await cursor.close()
            return row is not None
        else:
            cursor = await conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (table,),
            )
            row = await cursor.fetchone()
            return row is not None
    except Exception:
        return False


# ═════════════════════════════════════════════════════════════════════
#  🆕 v7.7.31: ثوابت خاصة باشتراك المطور الدائم
# ═════════════════════════════════════════════════════════════════════
_DEV_PROVIDER = 'dev_bypass'          # مُعرّف الاشتراك الدائم
_DEV_DURATION_DAYS = 36500            # 100 سنة


# =====================================================================
# 5) SubscriptionMixin
# =====================================================================
class SubscriptionMixin:
    """
    يتطلب أن الفئة الأم توفّر:
      self.fetchval/fetchone/fetchall/execute
      self.connection()/self.transaction()
      self._fetchone_with_conn/_fetchall_with_conn
      self._fetchval_with_conn/_execute_with_conn
      self._get_user_lock
    """

    # ═════════════════════════════════════════════════════════════════
    #  🆕 v7.7.31: كشف المطور (نفس منطق channels_posts)
    # ═════════════════════════════════════════════════════════════════

    def _is_dev_user(self, user_id: int) -> bool:
        """
        👑 v7.7.31: هل المستخدم مطور/مالك؟
        يُستخدم لمنح اشتراك دائم + تجاوز فحوصات الأهلية.
        """
        try:
            cfg = getattr(self, "CONFIG", None)
            if cfg is None:
                return False
            fn = getattr(cfg, "is_developer", None)
            if callable(fn):
                try:
                    return bool(fn(user_id))
                except Exception:
                    pass
            owner = getattr(cfg, "PRIMARY_OWNER_ID", 0) or 0
            devs = getattr(cfg, "DEVELOPER_IDS", ()) or ()
            try:
                devs = tuple(devs)
            except Exception:
                devs = ()
            return user_id == owner or user_id in devs
        except Exception as e:
            logger.debug(f"_is_dev_user: {e}")
            return False

    def _get_dev_ids(self) -> Tuple[int, ...]:
        """
        👑 v7.7.31: قائمة بكل معرّفات المطورين/المالك.
        تُستخدم في ensure_all_dev_subscriptions().
        """
        try:
            cfg = getattr(self, "CONFIG", None)
            if cfg is None:
                return ()
            ids = set()
            owner = getattr(cfg, "PRIMARY_OWNER_ID", 0) or 0
            if owner:
                ids.add(int(owner))
            devs = getattr(cfg, "DEVELOPER_IDS", ()) or ()
            try:
                for d in devs:
                    ids.add(int(d))
            except Exception:
                pass
            return tuple(sorted(ids))
        except Exception as e:
            logger.debug(f"_get_dev_ids: {e}")
            return ()

    # -----------------------------------------------------------------
    # Helper داخلي: جلب MAX(end_date) من الاشتراكات الفعّالة
    # -----------------------------------------------------------------
    async def _get_current_end(self, conn, user_id: int) -> Optional[datetime]:
        sql = (
            "SELECT MAX(end_date) FROM subscriptions "
            "WHERE user_id = {} AND status = 'active' "
            f"AND end_date > {_ph(2)}".format(_ph(1))
        )
        now_param = TimeUtils.utc_now() if USE_POSTGRES else TimeUtils.sql_iso()
        result = await self._fetchval_with_conn(conn, sql, user_id, now_param)
        return TimeUtils.safe_parse_iso(result) if result else None

    # -----------------------------------------------------------------
    # Helper: INSERT subscription (8 أعمدة)
    # -----------------------------------------------------------------
    async def _insert_subscription_simple(
        self, conn, user_id: int, plan_id: int,
        new_end: datetime, provider: str,
    ) -> bool:
        sql = (
            "INSERT INTO subscriptions "
            f"(user_id, plan_id, status, start_date, end_date, "
            " provider, created_at, updated_at) "
            "VALUES ({})".format(_phs(8))
        )
        if USE_POSTGRES:
            await self._execute_with_conn(
                conn, sql, user_id, plan_id, 'active',
                TimeUtils.utc_now(), new_end, provider,
                TimeUtils.utc_now(), TimeUtils.utc_now(),
            )
        else:
            await self._execute_with_conn(
                conn, sql, user_id, plan_id, 'active',
                TimeUtils.sql_iso(),
                new_end.strftime('%Y-%m-%d %H:%M:%S'), provider,
                TimeUtils.sql_iso(), TimeUtils.sql_iso(),
            )
        return True

    # -----------------------------------------------------------------
    # Helper: INSERT subscription (10 أعمدة)
    # -----------------------------------------------------------------
    async def _insert_subscription_full(
        self, conn, user_id: int, plan_id: int,
        new_end: datetime, provider: str,
        provider_sub_id: Optional[str] = None,
    ) -> bool:
        sql = (
            "INSERT INTO subscriptions "
            f"(user_id, plan_id, status, start_date, end_date, "
            f" auto_renew, provider, provider_subscription_id, "
            " created_at, updated_at) "
            "VALUES ({})".format(_phs(10))
        )
        if USE_POSTGRES:
            await self._execute_with_conn(
                conn, sql, user_id, plan_id, 'active',
                TimeUtils.utc_now(), new_end, 0, provider,
                provider_sub_id, TimeUtils.utc_now(), TimeUtils.utc_now(),
            )
        else:
            await self._execute_with_conn(
                conn, sql, user_id, plan_id, 'active',
                TimeUtils.sql_iso(),
                new_end.strftime('%Y-%m-%d %H:%M:%S'),
                0, provider, provider_sub_id,
                TimeUtils.sql_iso(), TimeUtils.sql_iso(),
            )
        return True

    # -----------------------------------------------------------------
    # Helper: UPSERT referral_rewards (+1 عدّاد، +3 أيام)
    # -----------------------------------------------------------------
    async def _upsert_referral_reward(self, conn, user_id: int) -> None:
        if USE_POSTGRES:
            sql = (
                "INSERT INTO referral_rewards "
                "(user_id, referral_count, total_reward_days, "
                " claimed_reward_days, last_referral_date) "
                "VALUES ($1, 1, 3, 0, $2) "
                "ON CONFLICT (user_id) DO UPDATE SET "
                " referral_count = referral_rewards.referral_count + 1, "
                " total_reward_days = referral_rewards.total_reward_days + 3, "
                " last_referral_date = $2"
            )
            await self._execute_with_conn(
                conn, sql, user_id, TimeUtils.utc_now()
            )
        elif USE_MYSQL:
            sql = (
                "INSERT INTO referral_rewards "
                "(user_id, referral_count, total_reward_days, "
                " claimed_reward_days, last_referral_date) "
                "VALUES (%s, 1, 3, 0, %s) "
                "ON DUPLICATE KEY UPDATE "
                " referral_count = referral_count + 1, "
                " total_reward_days = total_reward_days + 3, "
                " last_referral_date = VALUES(last_referral_date)"
            )
            await self._execute_with_conn(
                conn, sql, user_id, TimeUtils.sql_iso()
            )
        else:
            sql = (
                "INSERT INTO referral_rewards "
                "(user_id, referral_count, total_reward_days, "
                " claimed_reward_days, last_referral_date) "
                "VALUES (?, 1, 3, 0, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                " referral_count = referral_count + 1, "
                " total_reward_days = total_reward_days + 3, "
                " last_referral_date = ?"
            )
            await self._execute_with_conn(
                conn, sql, user_id, TimeUtils.sql_iso(), TimeUtils.sql_iso()
            )

    # -----------------------------------------------------------------
    # Helper: UPSERT user_points (+points)
    # -----------------------------------------------------------------
    async def _upsert_user_points(
        self, conn, user_id: int, points: int
    ) -> None:
        if USE_POSTGRES:
            sql = (
                "INSERT INTO user_points (user_id, points, last_updated) "
                "VALUES ($1, $2, $3) "
                "ON CONFLICT (user_id) DO UPDATE SET "
                " points = user_points.points + $2, last_updated = $3"
            )
            await self._execute_with_conn(
                conn, sql, user_id, points, TimeUtils.utc_now()
            )
        elif USE_MYSQL:
            sql = (
                "INSERT INTO user_points (user_id, points, last_updated) "
                "VALUES (%s, %s, %s) "
                "ON DUPLICATE KEY UPDATE "
                " points = points + VALUES(points), "
                " last_updated = VALUES(last_updated)"
            )
            await self._execute_with_conn(
                conn, sql, user_id, points, TimeUtils.sql_iso()
            )
        else:
            sql = (
                "INSERT INTO user_points (user_id, points, last_updated) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                " points = points + ?, last_updated = ?"
            )
            await self._execute_with_conn(
                conn, sql, user_id, points, TimeUtils.sql_iso(),
                points, TimeUtils.sql_iso(),
            )

    # -----------------------------------------------------------------
    # Helper: INSERT OR IGNORE صف referral_rewards فارغ
    # -----------------------------------------------------------------
    async def _ensure_referral_reward_row(self, conn, user_id: int) -> None:
        if USE_POSTGRES:
            sql = (
                "INSERT INTO referral_rewards "
                "(user_id, referral_count, total_reward_days, "
                " claimed_reward_days, last_referral_date) "
                "VALUES ($1, 0, 0, 0, NULL) "
                "ON CONFLICT (user_id) DO NOTHING"
            )
        elif USE_MYSQL:
            sql = (
                "INSERT IGNORE INTO referral_rewards "
                "(user_id, referral_count, total_reward_days, "
                " claimed_reward_days, last_referral_date) "
                "VALUES (%s, 0, 0, 0, NULL)"
            )
        else:
            sql = (
                "INSERT OR IGNORE INTO referral_rewards "
                "(user_id, referral_count, total_reward_days, "
                " claimed_reward_days, last_referral_date) "
                "VALUES (?, 0, 0, 0, NULL)"
            )
        await self._execute_with_conn(conn, sql, user_id)

    # -----------------------------------------------------------------
    # Helper: قراءة total_reward / claimed
    # -----------------------------------------------------------------
    async def _read_referral_reward(self, conn, user_id: int) -> Optional[Dict]:
        sql = (
            "SELECT COALESCE(total_reward_days, 0) AS total_reward, "
            "       COALESCE(claimed_reward_days, 0) AS claimed "
            "FROM referral_rewards WHERE user_id = {}".format(_ph(1))
        )
        return await self._fetchone_with_conn(conn, sql, user_id)

    # =================================================================
    #  🆕 v7.7.31: اشتراك المطور الدائم
    # =================================================================

    async def ensure_dev_subscription(self, user_id: int) -> bool:
        """
        👑 v7.7.31 DEV-5: يضمن أن المطور لديه اشتراك دائم نشط.

        - Idempotent: لا يُنشئ مرتين.
        - يستخدم provider='dev_bypass' كعلامة مميزة.
        - المدة: 36500 يوم (100 سنة).
        - لو لا توجد خطط نشطة → يفشل بهدوء (يرجع False).

        🔴 FIX-U13 (v7.7.32):
            يُستدعى هذا من bootstrap قبل تسجيل المطورين في users.
            بدون تأمين وجود المستخدم، يفشل INSERT subscriptions
            بـ FK violation (subscriptions.user_id REFERENCES users).
            الأثر: على أول تشغيل، لا يُنشَأ الاشتراك الدائم.

        🔴 FIX-U14 (v7.7.33):
            كان فحص وجود المستخدم يستخدم '?' hardcoded بدل {_ph(1)}،
            فيعمل على SQLite فقط ويفشل على PostgreSQL/MySQL
            بـ syntax error يُبتلع في except: debug.
            الأثر: إصلاح FIX-U13 لم يكن يعمل فعلياً على PG.
            الإصلاح: استخدام {_ph(1)} + رفع مستوى التسجيل إلى warning.

        Returns:
            True: الاشتراك الدائم موجود (سواء أنشأه الآن أو مسبقاً)
            False: المستخدم ليس مطوراً، أو لا توجد خطط، أو خطأ
        """
        if not self._is_dev_user(user_id):
            return False

        # 🔴 FIX-U13: تأكد من وجود المستخدم في users قبل أي INSERT
        # على subscriptions (FK constraint).
        # السبب: bot.py يستدعي pre_initialize() قبل register_user().
        # ensure_all_dev_subscriptions() تُستدعى داخل bootstrap
        # (قبل register_user) → المستخدم غير موجود → FK violation.
        #
        # 🔴 FIX-U14 (v7.7.33): استخدام {_ph(1)} بدل '?' hardcoded
        # — '?' صالح في SQLite فقط، ويفشل على PostgreSQL/MySQL.
        try:
            user_exists = await self.fetchval(
                "SELECT 1 FROM users WHERE user_id = {}".format(_ph(1)),
                (user_id,),
            )
            if not user_exists:
                logger.info(
                    "ℹ️ ensure_dev_subscription: "
                    "تسجيل المطور %s تلقائياً (كان مفقوداً)",
                    user_id,
                )
                try:
                    await self.register_user(user_id)
                except Exception as _reg_e:
                    logger.warning(
                        "⚠️ فشل register_user(%s): %s",
                        user_id, _reg_e,
                    )
                    return False
        except Exception as _e:
            # 🔴 FIX-U14: رفع المستوى من debug إلى warning —
            # فشل هذا الفحص يعني أن INSERT القادم سيفشل بـ FK
            # violation، فيجب أن يظهر في السجلات لا أن يختفي.
            logger.warning(
                "⚠️ ensure_dev_subscription: فشل فحص وجود المستخدم "
                "%s: %s — المتابعة قد تُفشل INSERT بـ FK",
                user_id, _e,
            )

        try:
            async with await self._get_user_lock(user_id):
                async with self.transaction() as conn:
                    # ─── فحص إذا كان الاشتراك الدائم موجوداً ───
                    sql_existing = (
                        "SELECT 1 FROM subscriptions "
                        "WHERE user_id = {} "
                        f"AND provider = {_ph(2)} "
                        f"AND status = 'active' "
                        f"AND end_date > {_ph(3)} "
                        "LIMIT 1".format(_ph(1))
                    )
                    now_param = (
                        TimeUtils.utc_now() if USE_POSTGRES
                        else TimeUtils.sql_iso()
                    )
                    existing = await self._fetchval_with_conn(
                        conn, sql_existing,
                        user_id, _DEV_PROVIDER, now_param,
                    )
                    if existing:
                        return True

                    # ─── البحث عن أي خطة نشطة (الأعلى سعراً) ───
                    plan_id = await self._fetchval_with_conn(
                        conn,
                        "SELECT id FROM plans WHERE is_active = 1 "
                        "ORDER BY price DESC LIMIT 1",
                    )
                    if not plan_id:
                        logger.warning(
                            f"⚠️ ensure_dev_subscription: لا توجد "
                            f"خطط نشطة — تعذّر منح اشتراك دائم "
                            f"للمستخدم {user_id}"
                        )
                        return False

                    # ─── إنشاء الاشتراك الدائم ───
                    far_future = (
                        TimeUtils.utc_now()
                        + timedelta(days=_DEV_DURATION_DAYS)
                    )
                    await self._insert_subscription_full(
                        conn, user_id, plan_id, far_future,
                        _DEV_PROVIDER,
                        provider_sub_id='permanent',
                    )
                    await self._refresh_user_subscription_end(
                        conn, user_id
                    )
                    await user_cache.invalidate(user_id)
                    logger.info(
                        f"👑 اشتراك دائم أُنشئ للمطور {user_id} "
                        f"(plan={plan_id}, +{_DEV_DURATION_DAYS} يوم)"
                    )
                    return True
        except Exception as e:
            logger.error(
                f"❌ ensure_dev_subscription({user_id}): {e}",
                exc_info=True,
            )
            return False

    async def ensure_all_dev_subscriptions(self) -> int:
        """
        👑 v7.7.31 DEV-6: حلقة على كل المطورين/المالك.
        تُستدعى عند بدء البوت من main.py.

        Returns:
            عدد المطورين الذين تم تأمين اشتراكهم بنجاح
        """
        dev_ids = self._get_dev_ids()
        if not dev_ids:
            logger.info(
                "ℹ️ ensure_all_dev_subscriptions: لا يوجد مطورون مُعرَّفون"
            )
            return 0

        count = 0
        for dev_id in dev_ids:
            if await self.ensure_dev_subscription(dev_id):
                count += 1
            else:
                logger.warning(
                    f"⚠️ فشل تأمين اشتراك دائم للمطور {dev_id}"
                )
        logger.info(
            f"👑 ensure_all_dev_subscriptions: "
            f"{count}/{len(dev_ids)} مطورين جاهزون"
        )
        return count

    # =================================================================
    # الاشتراك الأساسي
    # =================================================================
    async def has_active_subscription(self, user_id: int) -> bool:
        """
        ✅ v7.7.29: JOIN plans + p.is_active = 1
        👑 v7.7.31 DEV-2: bypass فوري للمطور (True دائماً).
        """
        # 👑 DEV-BYPASS
        if self._is_dev_user(user_id):
            return True

        sql = (
            "SELECT 1 FROM subscriptions s "
            "JOIN plans p ON s.plan_id = p.id "
            "WHERE s.user_id = {} AND s.status = 'active' "
            f"AND s.end_date > {_ph(2)} "
            f"AND p.is_active = 1 "
            "LIMIT 1".format(_ph(1))
        )
        now_param = TimeUtils.utc_now() if USE_POSTGRES else TimeUtils.sql_iso()
        result = await self.fetchval(sql, (user_id, now_param))
        return result is not None

    async def has_used_trial(self, user_id: int) -> bool:
        """
        👑 v7.7.31 DEV-3: bypass — المطور لم يستخدم التجربة
        (لأنه لديه اشتراك دائم، فلا داعي لمنحه تجربة).
        """
        # 👑 DEV-BYPASS: المطور لا يحتاج التجربة
        if self._is_dev_user(user_id):
            return False

        sql = "SELECT trial_used FROM users WHERE user_id = {}".format(_ph(1))
        result = await self.fetchval(sql, (user_id,), default=0)
        return result == 1

    async def activate_trial(self, user_id: int) -> int:
        """
        Returns:
            20   : تم تفعيل التجربة
            0    : فشل، أو المستخدم استخدم التجربة مسبقاً،
                   أو لا توجد خطة تجربة نشطة
            -1   : فُعّلت، لكن اشتراك المستخدم الحالي أطول

        ✅ v7.7.30 FIX-1: إزالة default=1 الخطير لـ trial_plan_id.
        👑 v7.7.31 DEV-4: bypass — المطور له اشتراك دائم → -1.
        """
        # 👑 DEV-BYPASS: تأمين اشتراك دائم ثم إرجاع -1
        if self._is_dev_user(user_id):
            await self.ensure_dev_subscription(user_id)
            logger.info(
                f"👑 activate_trial: المطور {user_id} "
                f"لديه اشتراك دائم — تجاهل التجربة"
            )
            return -1

        try:
            async with await self._get_user_lock(user_id):
                now = TimeUtils.utc_now()
                trial_end = now + timedelta(days=20)
                async with self.transaction() as conn:
                    trial_used = await self._fetchval_with_conn(
                        conn,
                        "SELECT trial_used FROM users WHERE user_id = {}".format(_ph(1)),
                        user_id,
                        default=1,
                    )
                    if trial_used == 1:
                        return 0

                    # ✅ v7.7.30 FIX-1: فحص صريح — لا fallback خطير
                    trial_plan_id = await self._fetchval_with_conn(
                        conn,
                        "SELECT id FROM plans WHERE name = 'تجربة' "
                        "AND is_active = 1 LIMIT 1",
                    )
                    if not trial_plan_id:
                        logger.warning(
                            f"⚠️ activate_trial: لا توجد خطة 'تجربة' "
                            f"نشطة — إجهاض التفعيل للمستخدم {user_id}"
                        )
                        return 0

                    current_end_dt = await self._get_current_end(conn, user_id)

                    if current_end_dt and current_end_dt > trial_end:
                        days_granted = -1
                        new_end = current_end_dt
                    else:
                        days_granted = 20
                        new_end = trial_end

                    sql_upd = (
                        "UPDATE users SET trial_used = 1, "
                        "updated_at = {} WHERE user_id = {}".format(_ph(1), _ph(2))
                    )
                    upd_now = (
                        TimeUtils.utc_now() if USE_POSTGRES
                        else TimeUtils.sql_iso()
                    )
                    await self._execute_with_conn(
                        conn, sql_upd, upd_now, user_id
                    )

                    sql_end = (
                        "UPDATE users SET subscription_end = {} "
                        "WHERE user_id = {}".format(_ph(1), _ph(2))
                    )
                    end_val = (
                        new_end if USE_POSTGRES
                        else new_end.strftime('%Y-%m-%d %H:%M:%S')
                    )
                    await self._execute_with_conn(
                        conn, sql_end, end_val, user_id
                    )

                    if days_granted > 0:
                        await self._insert_subscription_simple(
                            conn, user_id, trial_plan_id,
                            new_end, 'trial',
                        )

                    await self._refresh_user_subscription_end(conn, user_id)
                    await user_cache.invalidate(user_id)
                    return days_granted
        except Exception as e:
            logger.error(f"❌ activate_trial: {e}", exc_info=True)
            return 0

    # =================================================================
    # الإحالة (كود)
    # =================================================================
    async def get_referral_code(self, user_id: int) -> str:
        sql = "SELECT referral_code FROM users WHERE user_id = {}".format(_ph(1))
        result = await self.fetchval(sql, (user_id,), default=f"ref_{user_id}")
        return result if result else f"ref_{user_id}"

    async def get_user_by_referral_code(self, code: str) -> Optional[int]:
        sql = "SELECT user_id FROM users WHERE referral_code = {}".format(_ph(1))
        return await self.fetchval(sql, (code,))

    # =================================================================
    # الاشتراك النشط
    # =================================================================
    async def get_active_subscription(self, user_id: int) -> Optional[Dict]:
        sql = (
            "SELECT s.*, p.name, p.duration_days, p.max_channels, "
            "       p.max_posts, p.features "
            "FROM subscriptions s "
            "JOIN plans p ON s.plan_id = p.id "
            "WHERE s.user_id = {} AND s.status = 'active' "
            f"AND s.end_date > {_ph(2)} "
            "ORDER BY p.max_channels DESC, p.max_posts DESC, "
            "         s.end_date DESC LIMIT 1".format(_ph(1))
        )
        now_param = TimeUtils.utc_now() if USE_POSTGRES else TimeUtils.sql_iso()
        return await self.fetchone(sql, (user_id, now_param))

    async def get_active_plan(self, user_id: int) -> Optional[Dict]:
        sub = await self.get_active_subscription(user_id)
        if sub:
            # Existing entitlements remain valid when a plan is hidden from
            # new purchases; is_active only controls the sales catalog.
            return await self.fetchone(
                "SELECT * FROM plans WHERE id = {}".format(_ph(1)),
                (sub['plan_id'],),
            )
        return None

    async def get_subscription_end(self, user_id: int) -> Optional[datetime]:
        sql = "SELECT subscription_end FROM users WHERE user_id = {}".format(_ph(1))
        result = await self.fetchval(sql, (user_id,))
        return TimeUtils.safe_parse_iso(result) if result else None

    # =================================================================
    # الباقات
    # =================================================================
    async def get_plan(self, plan_id: int) -> Optional[Dict]:
        sql = "SELECT * FROM plans WHERE id = {} AND is_active = 1".format(_ph(1))
        return await self.fetchone(sql, (plan_id,))

    async def get_plan_by_name(self, name: str) -> Optional[Dict]:
        sql = (
            "SELECT * FROM plans WHERE name = {} "
            "AND is_active = 1 AND is_gift = 0 LIMIT 1".format(_ph(1))
        )
        return await self.fetchone(sql, (name,))

    async def get_all_plans(self) -> List[Dict]:
        return await self.fetchall(
            "SELECT * FROM plans WHERE is_active = 1 AND is_gift = 0 "
            "ORDER BY price"
        )

    async def get_gift_plans(self) -> List[Dict]:
        return await self.fetchall(
            "SELECT id, name, description, price, "
            "       duration_days AS days "
            "FROM plans WHERE is_active = 1 AND is_gift = 1 ORDER BY price"
        )

    async def get_gift_plan(self, plan_id: int) -> Optional[Dict]:
        sql = (
            "SELECT id, name, description, price, duration_days AS days "
            "FROM plans WHERE id = {} AND is_gift = 1 "
            f"AND is_active = 1".format(_ph(1))
        )
        return await self.fetchone(sql, (plan_id,))

    async def get_plan_for_invoice(self, plan_id: int) -> Optional[Dict]:
        """Load a non-gift plan for an already-issued pending invoice."""
        sql = (
            "SELECT * FROM plans WHERE id = {} "
            "AND (is_gift = 0 OR is_gift IS NULL)".format(_ph(1))
        )
        return await self.fetchone(sql, (plan_id,))

    async def get_gift_plan_for_invoice(self, plan_id: int) -> Optional[Dict]:
        """Load a gift plan for an already-issued pending invoice."""
        sql = (
            "SELECT id, name, description, price, duration_days AS days "
            "FROM plans WHERE id = {} AND is_gift = 1".format(_ph(1))
        )
        return await self.fetchone(sql, (plan_id,))

    # =================================================================
    # استرداد كود الهدية
    # =================================================================
    async def redeem_gift_code(self, user_id: int, code: str) -> tuple:
        """
        ✅ v7.7.29: UPDATE ذرّي (WHERE used_by IS NULL) لمنع سباق
        استرداد مزدوج للكود نفسه.
        """
        try:
            code = code.strip()
            async with await self._get_user_lock(user_id):
                async with self.transaction() as conn:
                    sql_gc = (
                        "SELECT * FROM gift_codes WHERE code = {}".format(_ph(1))
                    )
                    gift_code = await self._fetchone_with_conn(
                        conn, sql_gc, code
                    )
                    if not gift_code:
                        return False, 0
                    if gift_code['used_by']:
                        return False, 0
                    if gift_code['creator_id'] == user_id:
                        return False, -1

                    sql_plan = (
                        "SELECT id, name, description, price, "
                        "       duration_days AS days "
                        "FROM plans WHERE id = {} AND is_gift = 1"
                        .format(_ph(1))
                    )
                    plan = await self._fetchone_with_conn(
                        conn, sql_plan, gift_code['plan_id']
                    )
                    if not plan:
                        return False, 0

                    gift_days = gift_code.get("duration_days")
                    if gift_days is None:
                        gift_days = plan.get("days")
                    try:
                        gift_days = int(gift_days)
                    except (TypeError, ValueError):
                        return False, 0
                    if gift_days <= 0:
                        return False, 0

                    # ✅ v7.7.29: WHERE used_by IS NULL — منع سباق
                    sql_upd = (
                        "UPDATE gift_codes SET used_by = {}, "
                        f"used_at = {_ph(2)} "
                        "WHERE id = {} AND used_by IS NULL".format(_ph(1), _ph(3))
                    )
                    used_at = (
                        TimeUtils.utc_now() if USE_POSTGRES
                        else TimeUtils.sql_iso()
                    )
                    updated = await self._execute_with_conn(
                        conn, sql_upd, user_id, used_at, gift_code['id']
                    )
                    if updated == 0:
                        logger.info(
                            f"ℹ️ gift_code '{code}' سُبق في الاسترداد"
                        )
                        return False, 0

                    current_end = await self._get_current_end(conn, user_id)
                    now = TimeUtils.utc_now()
                    base = (
                        current_end if current_end and current_end > now
                        else now
                    )
                    new_end = base + timedelta(days=gift_days)

                    await self._insert_subscription_simple(
                        conn, user_id, gift_code['plan_id'],
                        new_end, 'gift',
                    )

                    await self._refresh_user_subscription_end(conn, user_id)
                    await user_cache.invalidate(user_id)
                    return True, gift_days
        except Exception as e:
            logger.error(f"❌ redeem_gift_code: {e}", exc_info=True)
            return False, 0

    # =================================================================
    # منح اشتراك يدوي
    # =================================================================
    async def grant_subscription_days(
        self, user_id: int, days: int,
        plan_id: Optional[int] = None, provider: str = 'manual',
    ) -> bool:
        try:
            if days <= 0:
                return False
            async with await self._get_user_lock(user_id):
                async with self.transaction() as conn:
                    sql_ex = (
                        "SELECT 1 FROM users WHERE user_id = {}".format(_ph(1))
                    )
                    exists = await self._fetchval_with_conn(
                        conn, sql_ex, user_id
                    )
                    if not exists:
                        return False

                    if not plan_id:
                        plan_id = await self._fetchval_with_conn(
                            conn,
                            "SELECT id FROM plans WHERE is_gift = 1 "
                            "AND is_active = 1 "
                            "ORDER BY max_channels DESC LIMIT 1",
                        )
                        if not plan_id:
                            plan_id = await self._fetchval_with_conn(
                                conn,
                                "SELECT id FROM plans WHERE name = 'شهر' "
                                "AND is_active = 1 LIMIT 1",
                            )
                            if not plan_id:
                                return False

                    current_end = await self._get_current_end(conn, user_id)
                    now = TimeUtils.utc_now()
                    base = (
                        current_end if current_end and current_end > now
                        else now
                    )
                    new_end = base + timedelta(days=days)

                    await self._insert_subscription_simple(
                        conn, user_id, plan_id, new_end, provider
                    )
                    await self._refresh_user_subscription_end(conn, user_id)
                    await user_cache.invalidate(user_id)
                    return True
        except Exception as e:
            logger.error(
                f"❌ grant_subscription_days: {e}", exc_info=True
            )
            return False

    # =================================================================
    # إنشاء اشتراك
    # =================================================================
    async def create_subscription(
        self, user_id: int, plan_id: int,
        provider: str = 'xtr', provider_sub_id: Optional[str] = None,
    ) -> int:
        """
        ✅ v7.7.30 FIX-3: جلب الخطة داخل الـ lock/transaction لمنع
        race مع تعطيل الخطة (is_active=0) بين الفحص والإدراج.
        """
        try:
            async with await self._get_user_lock(user_id):
                async with self.transaction() as conn:
                    # ✅ v7.7.30 FIX-3: فحص الخطة داخل المعاملة
                    sql_plan = (
                        "SELECT duration_days FROM plans "
                        "WHERE id = {} AND is_active = 1".format(_ph(1))
                    )
                    plan = await self._fetchone_with_conn(
                        conn, sql_plan, plan_id
                    )
                    if not plan:
                        logger.warning(
                            f"⚠️ create_subscription: الخطة {plan_id} "
                            f"غير نشطة/غير موجودة"
                        )
                        return 0

                    current_end = await self._get_current_end(conn, user_id)
                    now = TimeUtils.utc_now()
                    base = (
                        current_end if current_end and current_end > now
                        else now
                    )
                    new_end = base + timedelta(days=plan['duration_days'])

                    if USE_POSTGRES:
                        sql = (
                            "INSERT INTO subscriptions "
                            f"(user_id, plan_id, status, start_date, end_date, "
                            f" auto_renew, provider, provider_subscription_id, "
                            " created_at, updated_at) "
                            "VALUES ({}) "
                            f"RETURNING id".format(_phs(10))
                        )
                        row = await self._fetchone_with_conn(
                            conn, sql, user_id, plan_id, 'active',
                            TimeUtils.utc_now(), new_end, 0, provider,
                            provider_sub_id, TimeUtils.utc_now(),
                            TimeUtils.utc_now(),
                        )
                        sub_id = row['id'] if row else 0
                    elif USE_MYSQL:
                        sql = (
                            "INSERT INTO subscriptions "
                            f"(user_id, plan_id, status, start_date, end_date, "
                            f" auto_renew, provider, provider_subscription_id, "
                            " created_at, updated_at) "
                            "VALUES ({})".format(_phs(10))
                        )
                        cursor = await conn.cursor()
                        await cursor.execute(
                            sql,
                            (user_id, plan_id, 'active', TimeUtils.sql_iso(),
                             new_end.strftime('%Y-%m-%d %H:%M:%S'),
                             0, provider, provider_sub_id,
                             TimeUtils.sql_iso(), TimeUtils.sql_iso()),
                        )
                        sub_id = cursor.lastrowid
                        await cursor.close()
                    else:
                        sql = (
                            "INSERT INTO subscriptions "
                            f"(user_id, plan_id, status, start_date, end_date, "
                            f" auto_renew, provider, provider_subscription_id, "
                            " created_at, updated_at) "
                            "VALUES ({})".format(_phs(10))
                        )
                        cursor = await conn.execute(
                            sql,
                            (user_id, plan_id, 'active', TimeUtils.sql_iso(),
                             new_end.strftime('%Y-%m-%d %H:%M:%S'),
                             0, provider, provider_sub_id,
                             TimeUtils.sql_iso(), TimeUtils.sql_iso()),
                        )
                        sub_id = cursor.lastrowid or 0

                    await self._refresh_user_subscription_end(conn, user_id)
                    await user_cache.invalidate(user_id)
                    return sub_id
        except Exception as e:
            logger.error(f"❌ create_subscription: {e}", exc_info=True)
            return 0

    # =================================================================
    # انتهاء الاشتراكات
    # =================================================================
    async def expire_expired_subscriptions(self) -> int:
        """
        ✅ v7.7.29: تُرجع عدد الاشتراكات المُنتهية.
        👑 v7.7.31 DEV-7: استثناء provider='dev_bypass' من الإنهاء.
        """
        expired_count = 0
        try:
            async with self.transaction() as conn:
                if USE_POSTGRES:
                    soon_expiring = await self._fetchall_with_conn(
                        conn,
                        "SELECT DISTINCT user_id FROM subscriptions "
                        "WHERE status = 'active' "
                        "AND provider <> $1 "
                        "AND end_date <= CURRENT_TIMESTAMP AT TIME ZONE 'UTC'",
                        _DEV_PROVIDER,
                    )
                    expired_count = await self._execute_with_conn(
                        conn,
                        "UPDATE subscriptions SET status = 'expired' "
                        "WHERE status = 'active' "
                        "AND provider <> $1 "
                        "AND end_date <= CURRENT_TIMESTAMP AT TIME ZONE 'UTC'",
                        _DEV_PROVIDER,
                    )
                elif USE_MYSQL:
                    soon_expiring = await self._fetchall_with_conn(
                        conn,
                        "SELECT DISTINCT user_id FROM subscriptions "
                        "WHERE status = 'active' "
                        "AND provider <> %s "
                        "AND end_date <= UTC_TIMESTAMP()",
                        _DEV_PROVIDER,
                    )
                    expired_count = await self._execute_with_conn(
                        conn,
                        "UPDATE subscriptions SET status = 'expired' "
                        "WHERE status = 'active' "
                        "AND provider <> %s "
                        "AND end_date <= UTC_TIMESTAMP()",
                        _DEV_PROVIDER,
                    )
                else:
                    soon_expiring = await self._fetchall_with_conn(
                        conn,
                        "SELECT DISTINCT user_id FROM subscriptions "
                        "WHERE status = 'active' "
                        "AND provider <> ? "
                        "AND end_date <= datetime('now')",
                        _DEV_PROVIDER,
                    )
                    expired_count = await self._execute_with_conn(
                        conn,
                        "UPDATE subscriptions SET status = 'expired' "
                        "WHERE status = 'active' "
                        "AND provider <> ? "
                        "AND end_date <= datetime('now')",
                        _DEV_PROVIDER,
                    )

                for user in soon_expiring:
                    await self._refresh_user_subscription_end(
                        conn, user['user_id']
                    )
                    await user_cache.invalidate(user['user_id'])
        except Exception as e:
            logger.error(
                f"❌ expire_expired_subscriptions: {e}", exc_info=True
            )
        return expired_count or 0

    async def _refresh_user_subscription_end(self, conn, user_id: int) -> None:
        """
        يُحدّث users.subscription_end = MAX(end_date) للاشتراكات النشطة.
        لو لا يوجد اشتراك نشط → subscription_end = NULL.
        """
        if USE_POSTGRES:
            end = await self._fetchval_with_conn(
                conn,
                "SELECT MAX(end_date) FROM subscriptions "
                "WHERE user_id = $1 AND status = 'active' "
                "AND end_date > CURRENT_TIMESTAMP AT TIME ZONE 'UTC'",
                user_id,
            )
            await self._execute_with_conn(
                conn,
                "UPDATE users SET subscription_end = $1, updated_at = $2 "
                "WHERE user_id = $3",
                end, TimeUtils.utc_now(), user_id,
            )
        elif USE_MYSQL:
            end = await self._fetchval_with_conn(
                conn,
                "SELECT MAX(end_date) FROM subscriptions "
                "WHERE user_id = %s AND status = 'active' "
                "AND end_date > UTC_TIMESTAMP()",
                user_id,
            )
            await self._execute_with_conn(
                conn,
                "UPDATE users SET subscription_end = %s, updated_at = %s "
                "WHERE user_id = %s",
                end, TimeUtils.sql_iso(), user_id,
            )
        else:
            end = await self._fetchval_with_conn(
                conn,
                "SELECT MAX(end_date) FROM subscriptions "
                "WHERE user_id = ? AND status = 'active' "
                "AND end_date > datetime('now')",
                user_id,
            )
            await self._execute_with_conn(
                conn,
                "UPDATE users SET subscription_end = ?, updated_at = ? "
                "WHERE user_id = ?",
                end, TimeUtils.sql_iso(), user_id,
            )

    # =================================================================
    # الفواتير
    # =================================================================
    async def create_invoice(
        self, user_id: int, plan_id: int, amount: int,
        currency: str = 'XTR', provider: str = 'xtr',
        request_id: Optional[str] = None,
        duration_days: Optional[int] = None,
    ) -> str:
        """Create an invoice once per durable request_id when supplied."""
        if duration_days is None:
            plan_snapshot = await self.fetchone(
                "SELECT duration_days FROM plans WHERE id = {}".format(_ph(1)),
                (plan_id,),
            )
            duration_days = plan_snapshot.get("duration_days") if plan_snapshot else None
        try:
            duration_days = int(duration_days)
        except (TypeError, ValueError):
            raise ValueError("duration_days must be a positive integer")
        if duration_days <= 0:
            raise ValueError("duration_days must be a positive integer")

        created = (
            TimeUtils.utc_now() if USE_POSTGRES else TimeUtils.sql_iso()
        )

        if request_id:
            request_id = str(request_id).strip()
            if not request_id or len(request_id) > 128:
                raise ValueError("request_id must contain 1..128 characters")
            try:
                async with self.transaction() as conn:
                    existing = await self._fetchone_with_conn(
                        conn,
                        "SELECT invoice_number FROM invoice_requests "
                        f"WHERE request_id = {_ph(1)}",
                        request_id,
                    )
                    if existing and existing.get("invoice_number"):
                        return str(existing["invoice_number"])

                    number = (
                        f"INV-{TimeUtils.utc_now().strftime('%Y%m')}-"
                        f"{secrets.token_urlsafe(12).upper()}"
                    )
                    sql_invoice = (
                        "INSERT INTO invoices "
                        "(number, user_id, plan_id, amount, currency, status, "
                        "provider, created_at, duration_days) VALUES ({})".format(_phs(9))
                    )
                    inserted = await self._execute_with_conn(
                        conn, sql_invoice, number, user_id, plan_id, amount,
                        currency, "pending", provider, created, duration_days,
                    )
                    if inserted != 1:
                        raise RuntimeError("Invoice insert did not create one row")

                    sql_request = (
                        "INSERT INTO invoice_requests "
                        "(request_id, invoice_number, created_at) "
                        "VALUES ({})".format(_phs(3))
                    )
                    await self._execute_with_conn(
                        conn, sql_request, request_id, number, created,
                    )
                    return number
            except Exception as e:
                # A concurrent worker may have won the unique request_id race.
                # The failed transaction is rolled back before this lookup.
                try:
                    existing = await self.fetchone(
                        "SELECT invoice_number FROM invoice_requests "
                        f"WHERE request_id = {_ph(1)}",
                        (request_id,),
                    )
                except Exception:
                    logger.exception(
                        "Could not recover invoice request id=%s", request_id
                    )
                    raise RuntimeError(
                        "Invoice creation failed and its request could not be recovered"
                    ) from e
                if existing and existing.get("invoice_number"):
                    return str(existing["invoice_number"])
                logger.error(
                    "create_invoice failed for request_id=%s: %s",
                    request_id, e, exc_info=True,
                )
                # No invoice won the idempotency race. Propagate the original
                # database error so the durable webhook worker retries instead
                # of completing a purchase callback with an empty invoice.
                raise

        number = (
            f"INV-{TimeUtils.utc_now().strftime('%Y%m')}-"
            f"{secrets.token_urlsafe(12).upper()}"
        )
        sql = (
            "INSERT INTO invoices "
            f"(number, user_id, plan_id, amount, currency, status, "
            f" provider, created_at, duration_days) "
            "VALUES ({})".format(_phs(9))
        )
        result = await self.execute(
            sql, (number, user_id, plan_id, amount, currency,
                  'pending', provider, created, duration_days),
        )
        return number if result > 0 else ""

    async def claim_invoice_pre_checkout(
        self, invoice_number: str, query_id: str, ttl_seconds: int = 600,
    ) -> bool:
        """Allow one active Telegram pre-checkout per invoice.

        Re-delivery of the same query id is idempotent. A different query may
        claim the invoice only after the previous short checkout lease expires.
        """
        query_id = str(query_id or "").strip()
        if not query_id or len(query_id) > 255:
            return False
        now = TimeUtils.utc_now()
        cutoff = now - timedelta(seconds=max(60, int(ttl_seconds)))
        claimed_at = now if USE_POSTGRES else TimeUtils.sql_iso()
        expired_before = cutoff if USE_POSTGRES else cutoff.strftime("%Y-%m-%d %H:%M:%S")
        try:
            async with self.transaction() as conn:
                lock_suffix = " FOR UPDATE" if (USE_POSTGRES or USE_MYSQL) else ""
                invoice = await self._fetchone_with_conn(
                    conn,
                    "SELECT status FROM invoices WHERE number = {}".format(_ph(1))
                    + lock_suffix,
                    invoice_number,
                )
                if not invoice or invoice.get("status") != "pending":
                    return False

                existing = await self._fetchone_with_conn(
                    conn,
                    "SELECT query_id FROM invoice_checkout_claims "
                    f"WHERE invoice_number = {_ph(1)}",
                    invoice_number,
                )
                if existing:
                    if str(existing.get("query_id")) == query_id:
                        return True
                    changed = await self._execute_with_conn(
                        conn,
                        "UPDATE invoice_checkout_claims SET query_id = {}, "
                        "claimed_at = {} WHERE invoice_number = {} "
                        "AND claimed_at <= {}".format(
                            _ph(1), _ph(2), _ph(3), _ph(4)
                        ),
                        query_id, claimed_at, invoice_number, expired_before,
                    )
                    return changed == 1

                await self._execute_with_conn(
                    conn,
                    "INSERT INTO invoice_checkout_claims "
                    "(invoice_number, query_id, claimed_at) VALUES ({})"
                    .format(_phs(3)),
                    invoice_number, query_id, claimed_at,
                )
                return True
        except Exception as e:
            # Concurrent first claims may race on the invoice_number PK.
            # Recover only when this exact Telegram query already owns it.
            try:
                existing = await self.fetchone(
                    "SELECT query_id FROM invoice_checkout_claims "
                    f"WHERE invoice_number = {_ph(1)}",
                    (invoice_number,),
                )
                if existing and str(existing.get("query_id")) == query_id:
                    return True
            except Exception:
                logger.exception(
                    "Could not recover pre-checkout claim invoice=%s",
                    invoice_number,
                )
            logger.warning(
                "Could not claim pre-checkout invoice=%s query=%s: %s",
                invoice_number, query_id, e,
            )
            return False

    async def mark_invoice_paid(
        self, invoice_number: str, payment_id: str
    ) -> bool:
        """Atomically claim a pending invoice; duplicate payment updates return False."""
        sql = (
            "UPDATE invoices SET status = 'paid', "
            f"       provider_payment_id = {_ph(1)}, paid_at = {_ph(2)} "
            "WHERE number = {} AND status = 'pending' "
            "AND provider_payment_id IS NULL".format(_ph(3))
        )
        paid_at = TimeUtils.utc_now() if USE_POSTGRES else TimeUtils.sql_iso()
        return await self.execute(
            sql, (payment_id, paid_at, invoice_number)
        ) == 1

    async def _enqueue_payment_notification_with_conn(
        self, conn, event_key: str, user_id: int,
        message: str, parse_mode: Optional[str] = None,
    ) -> bool:
        """Insert a notification in the payment transaction that owns the event."""
        event_key = str(event_key or "").strip()
        if not event_key or len(event_key) > 191:
            raise ValueError("payment notification event_key must contain 1..191 characters")
        if not isinstance(message, str) or not message:
            raise ValueError("payment notification message must be non-empty")
        created = TimeUtils.utc_now() if USE_POSTGRES else TimeUtils.sql_iso()
        sql = (
            "INSERT OR IGNORE INTO payment_notification_outbox "
            "(event_key, user_id, message, parse_mode, status, "
            "attempts, next_attempt_at, created_at) "
            f"VALUES ({_phs(8)})"
        )
        inserted = await self._execute_with_conn(
            conn, sql, event_key, int(user_id), message, parse_mode,
            "pending", 0, created, created,
        )
        return inserted == 1

    async def enqueue_payment_notification(
        self, event_key: str, user_id: int,
        message: str, parse_mode: Optional[str] = None,
    ) -> bool:
        """Idempotently enqueue a recovery notice for an already-paid invoice."""
        async with self.transaction() as conn:
            return await self._enqueue_payment_notification_with_conn(
                conn, event_key, user_id, message, parse_mode
            )

    async def claim_payment_notification(
        self, lease_seconds: int = 120,
    ) -> Optional[Dict]:
        """Claim one due notification, count the attempt, and issue a unique lease.

        Counting at claim time also bounds rows reclaimed after worker crashes.
        """
        now_dt = TimeUtils.utc_now()
        now = (
            now_dt if (USE_POSTGRES or USE_MYSQL)
            else now_dt.strftime("%Y-%m-%d %H:%M:%S")
        )
        lease_dt = now_dt + timedelta(seconds=max(30, int(lease_seconds)))
        lease_until = (
            lease_dt if (USE_POSTGRES or USE_MYSQL)
            else lease_dt.strftime("%Y-%m-%d %H:%M:%S")
        )
        token = secrets.token_hex(16)
        async with self.transaction() as conn:
            sql_pick = (
                "SELECT id FROM payment_notification_outbox "
                f"WHERE next_attempt_at <= {_ph(1)} "
                "AND (status = 'pending' OR "
                "(status = 'processing' AND "
                f"(locked_until IS NULL OR locked_until <= {_ph(2)}))) "
                "ORDER BY id ASC LIMIT 1"
            )
            row = await self._fetchone_with_conn(conn, sql_pick, now, now)
            if not row:
                return None
            row_id = int(row["id"])
            sql_claim = (
                "UPDATE payment_notification_outbox "
                "SET attempts = attempts + 1, status = 'processing', "
                "claim_token = {}, locked_until = {} "
                "WHERE id = {} AND next_attempt_at <= {} "
                "AND (status = 'pending' OR "
                "(status = 'processing' AND "
                "(locked_until IS NULL OR locked_until <= {})))"
            ).format(_ph(1), _ph(2), _ph(3), _ph(4), _ph(5))
            changed = await self._execute_with_conn(
                conn, sql_claim, token, lease_until, row_id, now, now,
            )
            if changed != 1:
                return None
            sql_read = (
                "SELECT * FROM payment_notification_outbox "
                f"WHERE id = {_ph(1)} AND claim_token = {_ph(2)}"
            )
            return await self._fetchone_with_conn(conn, sql_read, row_id, token)

    async def renew_payment_notification_lease(
        self, row_id: int, claim_token: str, lease_seconds: int = 120,
    ) -> bool:
        """Renew only a still-live lease owned by this exact claim token."""
        now_dt = TimeUtils.utc_now()
        now = (
            now_dt if (USE_POSTGRES or USE_MYSQL)
            else now_dt.strftime("%Y-%m-%d %H:%M:%S")
        )
        lease_dt = now_dt + timedelta(seconds=max(30, int(lease_seconds)))
        lease_until = (
            lease_dt if (USE_POSTGRES or USE_MYSQL)
            else lease_dt.strftime("%Y-%m-%d %H:%M:%S")
        )
        sql = (
            "UPDATE payment_notification_outbox SET locked_until = {} "
            "WHERE id = {} AND claim_token = {} "
            "AND status = 'processing' AND locked_until > {}"
        ).format(_ph(1), _ph(2), _ph(3), _ph(4))
        return await self.execute(
            sql, (lease_until, row_id, claim_token, now)
        ) == 1

    async def mark_payment_notification_sent(
        self, row_id: int, claim_token: str,
    ) -> bool:
        """Acknowledge only while the caller's lease remains valid."""
        now = (
            TimeUtils.utc_now() if (USE_POSTGRES or USE_MYSQL)
            else TimeUtils.sql_iso()
        )
        sql = (
            "UPDATE payment_notification_outbox SET status = 'sent', "
            "sent_at = {}, message = '', parse_mode = NULL, "
            "locked_until = NULL, claim_token = NULL, "
            "last_error = NULL WHERE id = {} AND claim_token = {} "
            "AND status = 'processing' AND locked_until > {}"
        ).format(_ph(1), _ph(2), _ph(3), _ph(4))
        return await self.execute(
            sql, (now, row_id, claim_token, now)
        ) == 1

    async def retry_payment_notification(
        self, row_id: int, claim_token: str, attempt_number: int,
        error: str, max_attempts: int = 20,
    ) -> bool:
        """Schedule a retry or dead-letter only while this lease is still live."""
        attempt_number = max(1, int(attempt_number))
        dead = attempt_number >= max(1, int(max_attempts))
        delay = min(30 * (2 ** min(attempt_number - 1, 7)), 3600)
        now_dt = TimeUtils.utc_now()
        now = (
            now_dt if (USE_POSTGRES or USE_MYSQL)
            else now_dt.strftime("%Y-%m-%d %H:%M:%S")
        )
        next_dt = now_dt + timedelta(seconds=delay)
        next_at = (
            next_dt if (USE_POSTGRES or USE_MYSQL)
            else next_dt.strftime("%Y-%m-%d %H:%M:%S")
        )
        status = "dead" if dead else "pending"
        sql = (
            "UPDATE payment_notification_outbox SET "
            "status = {}, next_attempt_at = {}, "
            "locked_until = NULL, claim_token = NULL, last_error = {} "
            "WHERE id = {} AND claim_token = {} AND status = 'processing' "
            "AND locked_until > {}"
        ).format(_ph(1), _ph(2), _ph(3), _ph(4), _ph(5), _ph(6))
        changed = await self.execute(
            sql, (status, next_at, str(error)[:1000], row_id, claim_token, now)
        )
        if changed == 1 and dead:
            logger.critical(
                "PAYMENT NOTIFICATION DEAD: row=%s attempts=%s error=%s",
                row_id, attempt_number, str(error)[:300],
            )
        return changed == 1

    async def mark_gift_invoice_paid_and_create_code(
        self, invoice_number: str, user_id: int,
        payment_id: str, plan_id: int,
    ) -> Optional[str]:
        """Claim the invoice and create its gift code in one DB transaction."""
        try:
            async with self.transaction() as conn:
                invoice_snapshot = await self._fetchone_with_conn(
                    conn,
                    "SELECT duration_days FROM invoices "
                    "WHERE number = {} AND user_id = {} AND plan_id = {} "
                    "AND status = 'pending'".format(_ph(1), _ph(2), _ph(3)),
                    invoice_number, user_id, plan_id,
                )
                if not invoice_snapshot:
                    return None
                gift_days = invoice_snapshot.get("duration_days")
                if gift_days is None:
                    plan_snapshot = await self._fetchone_with_conn(
                        conn,
                        "SELECT duration_days FROM plans WHERE id = {}".format(_ph(1)),
                        plan_id,
                    )
                    gift_days = plan_snapshot.get("duration_days") if plan_snapshot else None
                try:
                    gift_days = int(gift_days)
                except (TypeError, ValueError):
                    return None
                if gift_days <= 0:
                    return None

                sql_paid = (
                    "UPDATE invoices SET status = 'paid', "
                    f"provider_payment_id = {_ph(1)}, paid_at = {_ph(2)} "
                    "WHERE number = {} AND user_id = {} AND plan_id = {} "
                    "AND status = 'pending' AND provider_payment_id IS NULL"
                    .format(_ph(3), _ph(4), _ph(5))
                )
                paid_at = (
                    TimeUtils.utc_now() if USE_POSTGRES
                    else TimeUtils.sql_iso()
                )
                changed = await self._execute_with_conn(
                    conn, sql_paid, payment_id, paid_at,
                    invoice_number, user_id, plan_id,
                )
                if changed != 1:
                    return None

                created = (
                    TimeUtils.utc_now() if USE_POSTGRES
                    else TimeUtils.sql_iso()
                )
                code = secrets.token_urlsafe(12)
                sql_gift = (
                    "INSERT INTO gift_codes "
                    f"(code, plan_id, creator_id, created_at, invoice_number, duration_days) "
                    f"VALUES ({_phs(6)})"
                )
                await self._execute_with_conn(
                    conn, sql_gift, code, plan_id, user_id,
                    created, invoice_number, gift_days,
                )
                # Gift code and delivery intent must commit atomically.
                await self._enqueue_payment_notification_with_conn(
                    conn,
                    f"gift:{invoice_number}",
                    user_id,
                    f"🎉 كود الهدية: <code>{code}</code>",
                    "HTML",
                )
                return code
        except Exception as e:
            logger.error(
                "❌ mark_gift_invoice_paid_and_create_code "
                "invoice=%s: %s", invoice_number, e, exc_info=True,
            )
            return None

    async def get_invoice(self, number: str) -> Optional[Dict]:
        sql = "SELECT * FROM invoices WHERE number = {}".format(_ph(1))
        return await self.fetchone(sql, (number,))

    async def get_invoice_by_request_id(
        self, request_id: str, user_id: int
    ) -> Optional[Dict]:
        """Recover the original invoice before re-resolving a mutable plan."""
        sql = (
            "SELECT i.* FROM invoices i "
            "JOIN invoice_requests r ON r.invoice_number = i.number "
            "WHERE r.request_id = {} AND i.user_id = {}"
            .format(_ph(1), _ph(2))
        )
        return await self.fetchone(sql, (str(request_id), user_id))

    async def get_user_invoices(
        self, user_id: int, limit: int = 20
    ) -> List[Dict]:
        sql = (
            "SELECT * FROM invoices WHERE user_id = {} "
            "ORDER BY created_at DESC LIMIT {}".format(_ph(1), _ph(2))
        )
        return await self.fetchall(sql, (user_id, limit))

    # =================================================================
    # سجلات الدفع
    # =================================================================
    async def add_payment_log(
        self, user_id: int, provider: str,
        event_type: str, data: dict,
    ) -> bool:
        sql = (
            "INSERT INTO payment_logs "
            f"(user_id, provider, event_type, data, created_at) "
            "VALUES ({})".format(_phs(5))
        )
        created = TimeUtils.utc_now() if USE_POSTGRES else TimeUtils.sql_iso()
        return await self.execute(
            sql, (user_id, provider, event_type, json.dumps(data), created)
        ) > 0

    async def activate_subscription_with_payment(
        self, user_id: int, invoice_number: str,
        payment_id: str, plan_id: int,
    ) -> bool:
        try:
            async with await self._get_user_lock(user_id):
                async with self.transaction() as conn:
                    sql_plan = (
                        "SELECT * FROM plans "
                        "WHERE id = {} "
                        "AND (is_gift = 0 OR is_gift IS NULL)".format(_ph(1))
                    )
                    plan = await self._fetchone_with_conn(
                        conn, sql_plan, plan_id
                    )
                    if not plan:
                        logger.error(f"❌ الخطة {plan_id} غير موجودة")
                        return False

                    sql_inv = (
                        "SELECT * FROM invoices "
                        "WHERE number = {} AND user_id = {} "
                        f"AND status = 'pending'".format(_ph(1), _ph(2))
                    )
                    invoice = await self._fetchone_with_conn(
                        conn, sql_inv, invoice_number, user_id
                    )
                    if not invoice:
                        logger.error(
                            f"❌ Invoice not found/pending: {invoice_number}"
                        )
                        return False
                    if invoice['plan_id'] != plan_id:
                        logger.error(
                            f"❌ Plan mismatch: invoice "
                            f"{invoice['plan_id']} vs {plan_id}"
                        )
                        return False
                    duration_days = invoice.get("duration_days")
                    if duration_days is None:
                        duration_days = plan.get("duration_days")
                    try:
                        duration_days = int(duration_days)
                    except (TypeError, ValueError):
                        logger.error(
                            "❌ Invalid duration snapshot for invoice %s",
                            invoice_number,
                        )
                        return False
                    if duration_days <= 0:
                        logger.error(
                            "❌ Non-positive duration snapshot for invoice %s",
                            invoice_number,
                        )
                        return False

                    sql_paid = (
                        "UPDATE invoices SET status = 'paid', "
                        f"       provider_payment_id = {_ph(1)}, "
                        f"       paid_at = {_ph(2)} "
                        "WHERE number = {} AND user_id = {} AND plan_id = {} "
                        "AND status = 'pending' AND provider_payment_id IS NULL"
                        .format(_ph(3), _ph(4), _ph(5))
                    )
                    paid_at = (
                        TimeUtils.utc_now() if USE_POSTGRES
                        else TimeUtils.sql_iso()
                    )
                    changed = await self._execute_with_conn(
                        conn, sql_paid, payment_id, paid_at,
                        invoice_number, user_id, plan_id,
                    )
                    if changed != 1:
                        logger.info(
                            "ℹ️ Payment already claimed or invoice changed: %s",
                            invoice_number,
                        )
                        return False

                    current_end = await self._get_current_end(conn, user_id)
                    now = TimeUtils.utc_now()
                    base = (
                        current_end if current_end and current_end > now
                        else now
                    )
                    new_end = base + timedelta(days=duration_days)

                    await self._insert_subscription_full(
                        conn, user_id, plan_id, new_end, 'xtr', payment_id
                    )
                    await self._refresh_user_subscription_end(conn, user_id)
                    await user_cache.invalidate(user_id)
                    # Persist delivery intent in the same transaction as the
                    # paid invoice and subscription entitlement.
                    plan_name = str(plan.get("name") or "الخطة")
                    await self._enqueue_payment_notification_with_conn(
                        conn,
                        f"subscription:{invoice_number}",
                        user_id,
                        f"✅ تم تفعيل اشتراك {plan_name}!",
                    )
                    return True
        except Exception as e:
            logger.error(
                f"❌ activate_subscription_with_payment: {e}",
                exc_info=True,
            )
            return False

    # =================================================================
    # إنشاء كود هدية
    # =================================================================
    async def create_gift_code(
        self, plan_id: int, creator_id: int,
        duration_days: Optional[int] = None,
    ) -> Optional[str]:
        try:
            if duration_days is None:
                plan_snapshot = await self.fetchone(
                    "SELECT duration_days FROM plans WHERE id = {}".format(_ph(1)),
                    (plan_id,),
                )
                duration_days = plan_snapshot.get("duration_days") if plan_snapshot else None
            duration_days = int(duration_days)
            if duration_days <= 0:
                return None
            sql = (
                "INSERT INTO gift_codes "
                f"(code, plan_id, creator_id, created_at, duration_days) "
                "VALUES ({})".format(_phs(5))
            )
            created = (
                TimeUtils.utc_now() if USE_POSTGRES
                else TimeUtils.sql_iso()
            )
            for _ in range(5):
                code = secrets.token_urlsafe(12)
                try:
                    async with self.transaction() as conn:
                        await self._execute_with_conn(
                            conn, sql, code, plan_id, creator_id, created,
                            duration_days,
                        )
                    return code
                except Exception as e:
                    msg = str(e).lower()
                    if "unique" in msg or "duplicate" in msg:
                        continue
                    logger.error(
                        f"❌ create_gift_code (non-dup): {e}",
                        exc_info=True,
                    )
                    return None
            return None
        except Exception as e:
            logger.error(f"❌ create_gift_code: {e}", exc_info=True)
            return None

    async def get_gift_code_for_invoice(
        self, invoice_number: str
    ) -> Optional[str]:
        """Return the already-issued code so duplicate updates can recover it."""
        sql = (
            "SELECT code FROM gift_codes WHERE invoice_number = {} "
            "ORDER BY id DESC LIMIT 1".format(_ph(1))
        )
        row = await self.fetchone(sql, (invoice_number,))
        return row.get("code") if row else None

    # =================================================================
    # الإحالات
    # =================================================================
    async def add_referral(
        self, referrer_id: int, referred_id: int
    ) -> bool:
        """
        ✅ v7.7.29: نطاق زمني [day_start, day_end) بدل date(created_at).
        ✅ v7.7.30 FIX-2: تمرير التواريخ كسلاسل نصية لـ MySQL/SQLite
        — يضمن تطابق تنسيق المقارنة مع القيم المخزّنة.
        """
        if referrer_id == referred_id:
            return False
        try:
            async with await self._get_user_lock(referrer_id):
                async with self.transaction() as conn:
                    now = TimeUtils.utc_now()
                    day_start = now.replace(
                        hour=0, minute=0, second=0, microsecond=0
                    )
                    day_end = day_start + timedelta(days=1)

                    sql_cnt = (
                        "SELECT COUNT(*) FROM referrals "
                        "WHERE referrer_id = {} "
                        f"AND created_at >= {_ph(2)} "
                        f"AND created_at < {_ph(3)}".format(_ph(1))
                    )

                    # ✅ v7.7.30 FIX-2: تمرير صريح حسب نوع DB
                    if USE_POSTGRES:
                        count = await self._fetchval_with_conn(
                            conn, sql_cnt,
                            referrer_id, day_start, day_end,
                            default=0,
                        )
                    else:
                        count = await self._fetchval_with_conn(
                            conn, sql_cnt,
                            referrer_id,
                            day_start.strftime('%Y-%m-%d %H:%M:%S'),
                            day_end.strftime('%Y-%m-%d %H:%M:%S'),
                            default=0,
                        )

                    max_ref = getattr(CONFIG, 'MAX_DAILY_REFERRALS', 10)
                    if count >= max_ref:
                        logger.warning(
                            f"⚠️ User {referrer_id} reached daily limit"
                        )
                        return False

                    if USE_POSTGRES:
                        sql_ins = (
                            "INSERT INTO referrals "
                            "(referrer_id, referred_id, created_at) "
                            "VALUES ($1, $2, $3) "
                            "ON CONFLICT (referrer_id, referred_id) "
                            "DO NOTHING"
                        )
                        ins_val = TimeUtils.utc_now()
                    elif USE_MYSQL:
                        sql_ins = (
                            "INSERT IGNORE INTO referrals "
                            "(referrer_id, referred_id, created_at) "
                            "VALUES (%s, %s, %s)"
                        )
                        ins_val = TimeUtils.sql_iso()
                    else:
                        sql_ins = (
                            "INSERT OR IGNORE INTO referrals "
                            "(referrer_id, referred_id, created_at) "
                            "VALUES (?, ?, ?)"
                        )
                        ins_val = TimeUtils.sql_iso()

                    inserted = await self._execute_with_conn(
                        conn, sql_ins, referrer_id, referred_id, ins_val
                    )

                    if inserted > 0:
                        await self._upsert_referral_reward(
                            conn, referrer_id
                        )
                        await self._upsert_user_points(conn, referrer_id, 5)
                        return True
                    return False
        except Exception as e:
            logger.error(f"❌ add_referral: {e}", exc_info=True)
            return False

    async def get_referral_stats(self, user_id: int) -> Dict:
        try:
            async with self.connection() as conn:
                await self._ensure_referral_reward_row(conn, user_id)

                sql_total = (
                    "SELECT COUNT(*) FROM referrals "
                    "WHERE referrer_id = {}".format(_ph(1))
                )
                total = await self._fetchval_with_conn(
                    conn, sql_total, user_id, default=0
                )

                reward = await self._read_referral_reward(conn, user_id)
                total_reward = reward['total_reward'] if reward else 0
                claimed = reward['claimed'] if reward else 0

            return {
                'total': total,
                'claimed': claimed,
                'available': max(0, total_reward - claimed),
            }
        except Exception as e:
            logger.error(f"❌ get_referral_stats: {e}", exc_info=True)
            return {'total': 0, 'claimed': 0, 'available': 0}

    async def claim_referral_reward(self, user_id: int) -> int:
        try:
            async with await self._get_user_lock(user_id):
                async with self.transaction() as conn:
                    await self._ensure_referral_reward_row(conn, user_id)
                    reward = await self._read_referral_reward(conn, user_id)

                    if not reward:
                        return 0
                    total_reward = reward['total_reward'] or 0
                    claimed = reward['claimed'] or 0
                    available = max(0, total_reward - claimed)
                    if available <= 0:
                        return 0

                    if USE_POSTGRES:
                        sql_plan = (
                            "SELECT s.plan_id FROM subscriptions s "
                            "JOIN plans p ON s.plan_id = p.id "
                            "WHERE s.user_id = $1 AND s.status = 'active' "
                            "AND s.end_date > $2 "
                            "ORDER BY p.max_channels DESC, "
                            "         p.max_posts DESC, "
                            "         s.end_date DESC LIMIT 1"
                        )
                        end_param = TimeUtils.utc_now()
                    elif USE_MYSQL:
                        sql_plan = (
                            "SELECT s.plan_id FROM subscriptions s "
                            "JOIN plans p ON s.plan_id = p.id "
                            "WHERE s.user_id = %s AND s.status = 'active' "
                            "AND s.end_date > %s "
                            "ORDER BY p.max_channels DESC, "
                            "         p.max_posts DESC, "
                            "         s.end_date DESC LIMIT 1"
                        )
                        end_param = TimeUtils.sql_iso()
                    else:
                        sql_plan = (
                            "SELECT s.plan_id FROM subscriptions s "
                            "JOIN plans p ON s.plan_id = p.id "
                            "WHERE s.user_id = ? AND s.status = 'active' "
                            "AND s.end_date > ? "
                            "ORDER BY p.max_channels DESC, "
                            "         p.max_posts DESC, "
                            "         s.end_date DESC LIMIT 1"
                        )
                        end_param = TimeUtils.sql_iso()

                    plan_id = await self._fetchval_with_conn(
                        conn, sql_plan, user_id, end_param
                    )

                    if not plan_id:
                        plan_id = await self._fetchval_with_conn(
                            conn,
                            "SELECT id FROM plans WHERE is_gift = 1 "
                            "AND is_active = 1 "
                            "ORDER BY max_channels DESC LIMIT 1",
                        )
                        if not plan_id:
                            plan_id = await self._fetchval_with_conn(
                                conn,
                                "SELECT id FROM plans WHERE name = 'شهر' "
                                "AND is_active = 1 LIMIT 1",
                            )
                            if not plan_id:
                                logger.warning(
                                    f"⚠️ لا توجد خطة نشطة للمستخدم {user_id}"
                                )
                                return 0

                    sql_upd = (
                        "UPDATE referral_rewards "
                        "SET claimed_reward_days = claimed_reward_days "
                        "  + {} WHERE user_id = {}".format(_ph(1), _ph(2))
                    )
                    await self._execute_with_conn(
                        conn, sql_upd, available, user_id
                    )

                    current_end = await self._get_current_end(conn, user_id)
                    now = TimeUtils.utc_now()
                    base = (
                        current_end if current_end and current_end > now
                        else now
                    )
                    new_end = base + timedelta(days=available)

                    await self._insert_subscription_simple(
                        conn, user_id, plan_id, new_end, 'referral'
                    )
                    await self._refresh_user_subscription_end(conn, user_id)
                    await user_cache.invalidate(user_id)
                    return available
        except Exception as e:
            logger.error(
                f"❌ claim_referral_reward: {e}", exc_info=True
            )
            return 0

    async def get_referrals_list(self, user_id: int) -> List[int]:
        sql = (
            "SELECT referred_id FROM referrals "
            "WHERE referrer_id = {} ORDER BY created_at DESC".format(_ph(1))
        )
        referrals = await self.fetchall(sql, (user_id,))
        return [ref['referred_id'] for ref in referrals]

    # =================================================================
    # التذكيرات
    # =================================================================
    async def get_users_for_reminder(self) -> List[Dict]:
        """
        ✅ v7.7.29: HAVING يكرر التعبير بدل استخدام alias —
        PostgreSQL لا يسمح بـ SELECT aliases في HAVING.

        📝 v7.7.30: EXTRACT(DAY FROM interval) يُقرّب لأسفل
        (سلوك مقصود — "الأيام المتبقية كاملة").

        👑 v7.7.31: المطور سيظهر تلقائياً (اشتراك دائم 100 سنة)
        لكن days_left سيكون ~36500 > reminder_days_before
        → لن يُدرج في النتائج (لا إزعاج).
        """
        now = TimeUtils.utc_now()
        if USE_POSTGRES:
            return await self.fetchall(
                """SELECT u.user_id, u.language, r.reminder_days_before,
                          EXTRACT(DAY FROM (MAX(s.end_date) - $1))
                              AS days_left,
                          r.last_reminder_sent
                   FROM users u
                   JOIN user_reminder_settings r ON u.user_id = r.user_id
                   JOIN subscriptions s ON u.user_id = s.user_id
                        AND s.status = 'active' AND s.end_date > $2
                   WHERE r.subscription_reminder = 1
                   GROUP BY u.user_id, u.language,
                            r.reminder_days_before, r.last_reminder_sent
                   HAVING EXTRACT(DAY FROM (MAX(s.end_date) - $1))
                              <= r.reminder_days_before
                      AND EXTRACT(DAY FROM (MAX(s.end_date) - $1)) > 0
                      AND (r.last_reminder_sent IS NULL
                           OR EXTRACT(DAY FROM
                                ($3 - r.last_reminder_sent)) >= 1)""",
                (now, now, now),
            )
        elif USE_MYSQL:
            now_str = now.strftime('%Y-%m-%d %H:%M:%S')
            return await self.fetchall(
                """SELECT u.user_id, u.language, r.reminder_days_before,
                          TIMESTAMPDIFF(DAY, %s, MAX(s.end_date))
                              AS days_left,
                          r.last_reminder_sent
                   FROM users u
                   JOIN user_reminder_settings r ON u.user_id = r.user_id
                   JOIN subscriptions s ON u.user_id = s.user_id
                        AND s.status = 'active' AND s.end_date > %s
                   WHERE r.subscription_reminder = 1
                   GROUP BY u.user_id, u.language,
                            r.reminder_days_before, r.last_reminder_sent
                   HAVING TIMESTAMPDIFF(DAY, %s, MAX(s.end_date))
                              <= r.reminder_days_before
                      AND TIMESTAMPDIFF(DAY, %s, MAX(s.end_date)) > 0
                      AND (r.last_reminder_sent IS NULL
                           OR TIMESTAMPDIFF(DAY,
                                r.last_reminder_sent, %s) >= 1)""",
                (now_str, now_str, now_str, now_str, now_str),
            )
        else:
            now_str = now.strftime('%Y-%m-%d %H:%M:%S')
            return await self.fetchall(
                """SELECT u.user_id, u.language, r.reminder_days_before,
                          CAST(julianday(MAX(s.end_date))
                               - julianday(?) AS INTEGER) AS days_left,
                          r.last_reminder_sent
                   FROM users u
                   JOIN user_reminder_settings r ON u.user_id = r.user_id
                   JOIN subscriptions s ON u.user_id = s.user_id
                        AND s.status = 'active' AND s.end_date > ?
                   WHERE r.subscription_reminder = 1
                   GROUP BY u.user_id, u.language,
                            r.reminder_days_before, r.last_reminder_sent
                   HAVING CAST(julianday(MAX(s.end_date))
                               - julianday(?) AS INTEGER)
                              <= r.reminder_days_before
                      AND CAST(julianday(MAX(s.end_date))
                               - julianday(?) AS INTEGER) > 0
                      AND (r.last_reminder_sent IS NULL
                           OR julianday(?) - julianday(r.last_reminder_sent)
                              >= 1)""",
                (now_str, now_str, now_str, now_str, now_str),
            )

    async def update_reminder_sent(self, user_id: int) -> bool:
        sql = (
            "UPDATE user_reminder_settings "
            "SET last_reminder_sent = {} WHERE user_id = {}".format(_ph(1), _ph(2))
        )
        sent_at = TimeUtils.utc_now() if USE_POSTGRES else TimeUtils.sql_iso()
        return await self.execute(sql, (sent_at, user_id)) > 0


# =====================================================================
# Aliases
# =====================================================================
SubscriptionsMixin = SubscriptionMixin


__all__ = [
    "SubscriptionMixin", "SubscriptionsMixin", "TimeUtils",
    "USE_POSTGRES", "USE_MYSQL", "PATHS", "CONFIG",
    "user_cache", "_table_exists", "_ph", "_phs",
    "_DEV_PROVIDER", "_DEV_DURATION_DAYS",
]