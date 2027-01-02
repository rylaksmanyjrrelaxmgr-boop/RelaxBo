#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
database_channels_posts.py - دوال القنوات والمنشورات (Mixin)
================================================================================
🆕 v7.5.31 (PUBLISH-TRIGGER-SAFETY-AUDIT):

    🟠 FIX-PD-2 (IMPORTANT): نقل _fire_publish_trigger إلى ما بعد commit.
        السبب المُكتشف:
          • trigger_auto_publish() يُستدعى داخل transaction.
          • إذا كان trigger_auto_publish() يقرأ DB (لا نعرف —
            غير موثّق)، فسيرى snapshot قبل الـ commit → قد
            لا يرى الصف الجديد → لا يُنشر.
          • حتى لو كان sync فقط (Event.set)، فحركته خارج tx
            أكثر أماناً (فصل مسؤوليات).

        الإصلاح:
          • في add_post: نقل _fire_publish_trigger بعد
            `async with self.transaction()` ينتهي (commit).
          • في add_posts: نفس النقل.

        الأثر:
          • auto_publish يرى الصف الجديد دائماً.
          • النشر خلال ~1-3s مضمون.
          • لا race مع snapshot قديم.

    🟠 FIX-TEXT-HASH-GUARD (IMPORTANT):
        fallback لـ _ensure_text_hash_column.
        السبب: database.py قديم قد لا يعرّف الدالة →
        AttributeError → transaction rollback.
        الآن: helper آمن _safe_ensure_text_hash_column
        يتحقق من وجود الدالة قبل استدعائها.

    🟡 FIX-TRIGGER-ASYNC (MINOR):
        دعم trigger_auto_publish إذا كان async (يرجع coroutine).
        السبب: _fire_publish_trigger كان sync-فقط. إذا أرجع
        trigger_auto_publish coroutine → RuntimeWarning
        "coroutine was never awaited".
        الآن: يُنشأ task إذا كان coroutine، أو يُغلق الـ coroutine
        بأمان إذا لا يوجد loop.

    🟡 FIX-CLEANUP-1 (COSMETIC):
        حذف `if total > 0:` المكرر في add_posts.

    🟡 FIX-NO-TRIGGER-IN-TX (MINOR):
        في add_post، _fire_publish_trigger لا يُستدعى إذا فشل
        الإدراج (post_id=None). الكود الأصلي يتحقق بالفعل،
        لكن مع النقل خارج tx الفحص أصبح واضحاً.

    ✅ محفوظ من v7.5.30:
        FIX-PD-1 (auto-publish trigger)
    ✅ محفوظ من v7.5.29:
        FIX-J1 (get_channel_by_id)
    ✅ محفوظ من v7.5.28..v7.5.23:
        كل التحسينات السابقة.

🆕 v7.5.30 (FIX-PD-1: AUTO-PUBLISH-TRIGGER) — محفوظ.
🆕 v7.5.29 (FIX-J1) — محفوظ.
🆕 v7.5.28 (REVIEW-FIXES-2026) — محفوظ.
🆕 v7.5.27 (SOFT-DELETE-CONSISTENCY) — محفوظ.
🆕 v7.5.26 (CACHE-RACE-FIXES) — محفوظ.
🆕 v7.5.25 (PRECISION-FIXES) — محفوظ.
🆕 v7.5.24 (DEVELOPER-BYPASS-FIX) — محفوظ.
🆕 v7.5.23 (SOFT-DELETE-INTEGRATION) — محفوظ.
================================================================================
"""

import random
import logging
import json
from datetime import timedelta
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


def _fire_publish_trigger(source: str = "unknown") -> None:
    """
    🆕 v7.5.30 FIX-PD-1: إطلاق إشارة النشر الفوري.

    🟡 v7.5.31 FIX-TRIGGER-ASYNC: دعم sync + async trigger.

    lazy import لتجنّب circular import:
      database_channels_posts → database → utils → database

    آمنة تماماً — تفشل بصمت إذا كانت utils قديمة (بدون الدالة).
    """
    try:
        from utils import trigger_auto_publish

        result = trigger_auto_publish()

        # 🟡 v7.5.31 FIX-TRIGGER-ASYNC: دعم coroutine
        if hasattr(result, "__await__"):
            try:
                import asyncio
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(result)
                    logger.debug(
                        f"⚡ _fire_publish_trigger: async scheduled "
                        f"(source={source})"
                    )
                except RuntimeError:
                    # لا event loop → أغلق الـ coroutine بأمان
                    try:
                        result.close()
                    except Exception:
                        pass
                    logger.debug(
                        f"⚡ _fire_publish_trigger: coroutine closed "
                        f"(no loop, source={source})"
                    )
            except Exception as _e:
                logger.debug(
                    f"⚠️ _fire_publish_trigger (async): {_e}"
                )
        else:
            logger.debug(
                f"⚡ _fire_publish_trigger: sync ok (source={source})"
            )
    except ImportError as _ie:
        logger.debug(
            f"ℹ️ _fire_publish_trigger: "
            f"utils.trigger_auto_publish غير متاح ({_ie})"
        )
    except Exception as _e:
        logger.debug(
            f"⚠️ _fire_publish_trigger ({source}): "
            f"{type(_e).__name__}: {_e}"
        )


class ChannelsPostsMixin:
    """
    Mixin يجمع دوال القنوات والمنشورات.
    """

    # ✅ v7.5.25 FIX-1: كاش على مستوى الـ instance (لا global)
    _removed_col_cache: Optional[bool] = None

    def _is_dev_user(self, user_id: int) -> bool:
        """
        ✅ v7.5.24 DEV-FIX: هل المستخدم مطور/مالك؟
        يُستخدم لتجاوز فحوصات الحدود (max_channels, max_posts).
        """
        try:
            cfg = getattr(self, "CONFIG", None)
            if cfg is None:
                return False
            fn = getattr(cfg, "is_developer", None)
            if callable(fn):
                return bool(fn(user_id))
            owner = getattr(cfg, "PRIMARY_OWNER_ID", 0) or 0
            devs = getattr(cfg, "DEVELOPER_IDS", ()) or ()
            return user_id == owner or user_id in devs
        except Exception as e:
            logger.debug(f"_is_dev_user: {e}")
            return False

    # ═════════════════════════════════════════════════════════════════
    #          ✅ v7.5.23: فحص وجود عمود removed_at (cached)
    # ═════════════════════════════════════════════════════════════════

    async def _has_removed_at_column(self) -> bool:
        cached = getattr(self, "_removed_col_cache", None)
        if cached is not None:
            return cached

        try:
            from database import USE_POSTGRES, USE_MYSQL

            if USE_POSTGRES:
                exists = await self.fetchval(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'user_channels' "
                    "AND column_name = 'removed_at' "
                    "AND table_schema = current_schema()"
                )
            elif USE_MYSQL:
                exists = await self.fetchval(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE TABLE_SCHEMA = DATABASE() "
                    "AND TABLE_NAME = 'user_channels' "
                    "AND COLUMN_NAME = 'removed_at'"
                )
            else:
                cursor = await self.execute(
                    "PRAGMA table_info(user_channels)"
                )
                try:
                    rows = await cursor.fetchall()
                    exists = any(
                        (r[1] if isinstance(r, tuple) else r.get('name'))
                        == 'removed_at'
                        for r in rows
                    )
                finally:
                    try:
                        await cursor.close()
                    except Exception:
                        pass

            self._removed_col_cache = bool(exists)
            if self._removed_col_cache:
                logger.info(
                    "✅ user_channels.removed_at موجود — "
                    "Soft Delete مُفعَّل"
                )
            else:
                logger.info(
                    "ℹ️ user_channels.removed_at غير موجود — "
                    "ترقية database_tables.py مطلوبة"
                )
            return self._removed_col_cache

        except Exception as e:
            logger.debug(f"_has_removed_at_column: {e}")
            self._removed_col_cache = False
            return False

    # ═════════════════════════════════════════════════════════════════
    #   🆕 v7.5.31 FIX-TEXT-HASH-GUARD: fallback آمن
    # ═════════════════════════════════════════════════════════════════

    async def _safe_ensure_text_hash_column(self, conn) -> bool:
        """
        🆕 v7.5.31: fallback آمن لـ _ensure_text_hash_column.

        السبب: database.py قديم قد لا يعرّف الدالة →
        AttributeError يرمي داخل transaction → rollback.

        Returns:
            True إذا كان العمود موجوداً أو تم إنشاؤه.
            False إذا لم تكن الدالة متاحة (transaction يستمر
            بدون text_hash — fallback على text match).
        """
        try:
            fn = getattr(self, "_ensure_text_hash_column", None)
            if not callable(fn):
                logger.debug(
                    "_safe_ensure_text_hash_column: "
                    "_ensure_text_hash_column غير موجودة — "
                    "fallback على text match"
                )
                return False
            result = fn(conn)
            if hasattr(result, "__await__"):
                result = await result
            return bool(result)
        except Exception as e:
            logger.debug(
                f"_safe_ensure_text_hash_column: "
                f"{type(e).__name__}: {e}"
            )
            return False

    # ═════════════════════════════════════════════════════════════════
    #     ✅ v7.5.26: Helper لإبطال كاش القناة الخاصة بمنشور
    # ═════════════════════════════════════════════════════════════════

    async def _invalidate_post_cache(self, post_id: int) -> None:
        """
        ✅ v7.5.26 FIX-A/B: إبطال كاش القناة الخاصة بالمنشور فقط.
        """
        from database import CACHE_AVAILABLE, posts_cache

        if not CACHE_AVAILABLE:
            return

        try:
            channel_db_id = await self.fetchval(
                "SELECT channel_db_id FROM posts WHERE id = ?",
                (post_id,),
            )
            if channel_db_id is not None:
                try:
                    await posts_cache.invalidate(channel_db_id)
                except TypeError:
                    await posts_cache.invalidate()
            else:
                await posts_cache.invalidate()
        except Exception as e:
            logger.debug(
                f"_invalidate_post_cache({post_id}): "
                f"{type(e).__name__}: {e}"
            )
            # A failed channel lookup must not leave a stale next-post
            # cache entry eligible for publication. Fall back to clearing
            # all post caches when targeted invalidation cannot be trusted.
            try:
                await posts_cache.invalidate()
            except Exception as invalidate_error:
                logger.warning(
                    "_invalidate_post_cache(%s): global fallback failed: "
                    "%s: %s",
                    post_id, type(invalidate_error).__name__,
                    invalidate_error,
                )

    # ═════════════════════════════════════════════════════════════════
    #                    🎬 دوال القنوات
    # ═════════════════════════════════════════════════════════════════

    async def add_channel(
        self, user_id: int, channel_id: int, channel_name: str,
        set_active: bool = True
    ) -> Optional[Dict]:
        """
        إضافة قناة جديدة.

        ✅ v7.5.24 DEV-FIX-1: تجاوز فحص max_channels للمطور/المالك.

        Returns:
            dict: {id, channel_id, channel_name, posts_count}
            None: في حال الفشل
        """
        from database import USE_POSTGRES, USE_MYSQL, TimeUtils
        from database import internal_cache, CACHE_AVAILABLE
        from database import invalidate_user_cache, channels_cache

        try:
            channel_id = int(channel_id)
            is_dev = self._is_dev_user(user_id)

            async with await self._get_user_lock(user_id):
                async with self.transaction() as conn:
                    # ─── 1) فحص حدود الباقة ───
                    if not is_dev:
                        if USE_POSTGRES:
                            plan_row = await self._fetchone_with_conn(
                                conn,
                                """SELECT (SELECT max_channels FROM subscriptions s JOIN plans p ON s.plan_id = p.id
                                          WHERE s.user_id = $1 AND s.status = 'active' AND s.end_date > $2
                                          ORDER BY p.max_channels DESC, p.max_posts DESC, s.end_date DESC LIMIT 1) as max_channels,
                                          (SELECT COUNT(*) FROM user_channels WHERE user_id = $1 AND banned = 0) as cnt""",
                                user_id, TimeUtils.utc_now(),
                            )
                        elif USE_MYSQL:
                            plan_row = await self._fetchone_with_conn(
                                conn,
                                """SELECT (SELECT max_channels FROM subscriptions s JOIN plans p ON s.plan_id = p.id
                                          WHERE s.user_id = %s AND s.status = 'active' AND s.end_date > %s
                                          ORDER BY p.max_channels DESC, p.max_posts DESC, s.end_date DESC LIMIT 1) as max_channels,
                                          (SELECT COUNT(*) FROM user_channels WHERE user_id = %s AND banned = 0) as cnt""",
                                user_id, TimeUtils.sql_iso(), user_id,
                            )
                        else:
                            plan_row = await self._fetchone_with_conn(
                                conn,
                                """SELECT (SELECT max_channels FROM subscriptions s JOIN plans p ON s.plan_id = p.id
                                          WHERE s.user_id = ? AND s.status = 'active' AND s.end_date > ?
                                          ORDER BY p.max_channels DESC, p.max_posts DESC, s.end_date DESC LIMIT 1) as max_channels,
                                          (SELECT COUNT(*) FROM user_channels WHERE user_id = ? AND banned = 0) as cnt""",
                                user_id, TimeUtils.sql_iso(), user_id,
                            )

                        if not plan_row:
                            return None
                        max_channels = plan_row["max_channels"] or 0
                        current_count = plan_row["cnt"] or 0
                        if current_count >= max_channels:
                            logger.warning(
                                f"⚠️ المستخدم {user_id} تجاوز الحد "
                                f"الأقصى للقنوات ({max_channels})"
                            )
                            return None

                    # ─── 2) إدراج أو تحديث القناة ───
                    # 📝 ملاحظة مقصودة: لا فلترة removed_at هنا —
                    #    نُريد إيجاد القناة المُزالة لاسترجاعها.
                    existing = await self._fetchone_with_conn(
                        conn,
                        "SELECT id FROM user_channels "
                        "WHERE user_id = ? AND channel_id = ?",
                        user_id, channel_id,
                    )
                    if existing:
                        ch_db_id = existing["id"]
                        if await self._has_removed_at_column():
                            await self._execute_with_conn(
                                conn,
                                "UPDATE user_channels "
                                "SET channel_name = ?, banned = 0, "
                                "    removed_at = NULL, "
                                "    removal_reason = NULL "
                                "WHERE id = ?",
                                channel_name, ch_db_id,
                            )
                            logger.info(
                                f"♻️ استرجاع القناة {ch_db_id} "
                                f"(user={user_id}, ch_id={channel_id})"
                            )
                        else:
                            await self._execute_with_conn(
                                conn,
                                "UPDATE user_channels "
                                "SET channel_name = ?, banned = 0 "
                                "WHERE id = ?",
                                channel_name, ch_db_id,
                            )
                        is_new = False
                    else:
                        if USE_POSTGRES:
                            row = await self._fetchone_with_conn(
                                conn,
                                "INSERT INTO user_channels "
                                "(user_id, channel_id, channel_name, created_at) "
                                "VALUES ($1, $2, $3, $4) RETURNING id",
                                user_id, channel_id, channel_name,
                                TimeUtils.utc_now(),
                            )
                            ch_db_id = row["id"]
                        elif USE_MYSQL:
                            cursor = await conn.cursor()
                            await cursor.execute(
                                "INSERT INTO user_channels "
                                "(user_id, channel_id, channel_name, created_at) "
                                "VALUES (%s, %s, %s, %s)",
                                (user_id, channel_id, channel_name,
                                 TimeUtils.sql_iso()),
                            )
                            ch_db_id = cursor.lastrowid
                            await cursor.close()
                        else:
                            cursor = await conn.execute(
                                "INSERT INTO user_channels "
                                "(user_id, channel_id, channel_name, created_at) "
                                "VALUES (?,?,?,?)",
                                (user_id, channel_id, channel_name,
                                 TimeUtils.sql_iso()),
                            )
                            ch_db_id = cursor.lastrowid
                        is_new = True

                    # ─── 3) تعيين القناة النشطة ───
                    if set_active:
                        await self._execute_with_conn(
                            conn,
                            "UPDATE users SET active_channel = ? "
                            "WHERE user_id = ?",
                            ch_db_id, user_id,
                        )

                    # ─── 4) إعداد الجدولة ───
                    delay_seconds = random.randint(5, 30) + (user_id % 10)
                    next_publish = (
                        TimeUtils.utc_now()
                        + timedelta(seconds=delay_seconds)
                    )

                    if USE_POSTGRES:
                        await self._execute_with_conn(
                            conn,
                            """INSERT INTO schedule
                               (channel_db_id, schedule_type,
                                interval_minutes, next_publish_date)
                               VALUES ($1, 'interval_minutes', 12, $2)
                               ON CONFLICT (channel_db_id) DO UPDATE SET
                                   schedule_type = EXCLUDED.schedule_type,
                                   interval_minutes = EXCLUDED.interval_minutes,
                                   next_publish_date = EXCLUDED.next_publish_date""",
                            ch_db_id, next_publish,
                        )
                    elif USE_MYSQL:
                        await self._execute_with_conn(
                            conn,
                            """INSERT INTO schedule
                               (channel_db_id, schedule_type,
                                interval_minutes, next_publish_date)
                               VALUES (%s, 'interval_minutes', 12, %s)
                               ON DUPLICATE KEY UPDATE
                                   schedule_type = VALUES(schedule_type),
                                   interval_minutes = VALUES(interval_minutes),
                                   next_publish_date = VALUES(next_publish_date)""",
                            ch_db_id,
                            next_publish.strftime("%Y-%m-%d %H:%M:%S"),
                        )
                    else:
                        await self._execute_with_conn(
                            conn,
                            """INSERT INTO schedule
                               (channel_db_id, schedule_type,
                                interval_minutes, next_publish_date)
                               VALUES (?, 'interval_minutes', 12, ?)
                               ON CONFLICT(channel_db_id) DO UPDATE SET
                                   schedule_type = excluded.schedule_type,
                                   interval_minutes = excluded.interval_minutes,
                                   next_publish_date = excluded.next_publish_date""",
                            ch_db_id,
                            next_publish.strftime("%Y-%m-%d %H:%M:%S"),
                        )

                    # ─── 5) last_publish ───
                    if USE_POSTGRES:
                        await self._execute_with_conn(
                            conn,
                            "INSERT INTO last_publish "
                            "(channel_db_id, last_publish_time) "
                            "VALUES ($1, $2) "
                            "ON CONFLICT (channel_db_id) DO NOTHING",
                            ch_db_id, next_publish,
                        )
                    elif USE_MYSQL:
                        await self._execute_with_conn(
                            conn,
                            "INSERT IGNORE INTO last_publish "
                            "(channel_db_id, last_publish_time) "
                            "VALUES (%s, %s)",
                            ch_db_id,
                            next_publish.strftime("%Y-%m-%d %H:%M:%S"),
                        )
                    else:
                        await self._execute_with_conn(
                            conn,
                            "INSERT OR IGNORE INTO last_publish "
                            "(channel_db_id, last_publish_time) "
                            "VALUES (?, ?)",
                            ch_db_id,
                            next_publish.strftime("%Y-%m-%d %H:%M:%S"),
                        )

                    # ─── 6) منح نقاط ───
                    if is_new:
                        if USE_POSTGRES:
                            await self._execute_with_conn(
                                conn,
                                "INSERT INTO user_points "
                                "(user_id, points, last_updated) "
                                "VALUES ($1, 10, $2) "
                                "ON CONFLICT (user_id) DO UPDATE SET "
                                "points = user_points.points + 10, "
                                "last_updated = $2",
                                user_id, TimeUtils.utc_now(),
                            )
                        elif USE_MYSQL:
                            await self._execute_with_conn(
                                conn,
                                "INSERT INTO user_points "
                                "(user_id, points, last_updated) "
                                "VALUES (%s, 10, %s) "
                                "ON DUPLICATE KEY UPDATE "
                                "points = points + 10, last_updated = %s",
                                user_id, TimeUtils.sql_iso(),
                                TimeUtils.sql_iso(),
                            )
                        else:
                            await self._execute_with_conn(
                                conn,
                                "INSERT INTO user_points "
                                "(user_id, points, last_updated) "
                                "VALUES (?,10,?) "
                                "ON CONFLICT(user_id) DO UPDATE SET "
                                "points = points + 10, last_updated = ?",
                                user_id, TimeUtils.sql_iso(),
                                TimeUtils.sql_iso(),
                            )

                    # ─── 7) عدد المنشورات ───
                    posts_count = await self._fetchval_with_conn(
                        conn,
                        "SELECT COUNT(*) FROM posts "
                        "WHERE channel_db_id = ? AND published = 0",
                        ch_db_id, default=0,
                    )

                    # ─── 8) إبطال الكاش ───
                    await internal_cache.invalidate(f"user_{user_id}")
                    await internal_cache.invalidate(
                        f"channel_info_{ch_db_id}"
                    )
                    await internal_cache.invalidate(
                        f"start_data_{user_id}"
                    )
                    if CACHE_AVAILABLE:
                        await invalidate_user_cache(user_id)
                        await channels_cache.invalidate(user_id)

                    return {
                        "id": ch_db_id,
                        "channel_id": channel_id,
                        "channel_name": channel_name,
                        "posts_count": posts_count,
                    }
        except Exception as e:
            logger.error(
                f"❌ Error in add_channel: {e}", exc_info=True
            )
            return None

    async def get_active_channel(self, user_id: int) -> Optional[int]:
        has_removed = await self._has_removed_at_column()

        result = await self.fetchval(
            "SELECT active_channel FROM users WHERE user_id = ?",
            (user_id,),
        )
        if result:
            if has_removed:
                banned = await self.fetchval(
                    "SELECT banned FROM user_channels "
                    "WHERE id = ? AND user_id = ? "
                    "AND removed_at IS NULL",
                    (result, user_id), default=1,
                )
            else:
                banned = await self.fetchval(
                    "SELECT banned FROM user_channels "
                    "WHERE id = ? AND user_id = ?",
                    (result, user_id), default=1,
                )
            if banned == 0:
                return result

        if has_removed:
            return await self.fetchval(
                "SELECT id FROM user_channels "
                "WHERE user_id = ? AND banned = 0 "
                "AND removed_at IS NULL "
                "ORDER BY id LIMIT 1",
                (user_id,),
            )
        return await self.fetchval(
            "SELECT id FROM user_channels "
            "WHERE user_id = ? AND banned = 0 ORDER BY id LIMIT 1",
            (user_id,),
        )

    async def set_active_channel(
        self, user_id: int, channel_db_id: int
    ) -> bool:
        from database import internal_cache, CACHE_AVAILABLE
        from database import invalidate_user_cache, channels_cache

        if await self._has_removed_at_column():
            exists = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id = ? AND user_id = ? AND banned = 0 "
                "AND removed_at IS NULL",
                (channel_db_id, user_id),
            )
        else:
            exists = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id = ? AND user_id = ? AND banned = 0",
                (channel_db_id, user_id),
            )
        if not exists:
            return False

        result = await self.execute(
            "UPDATE users SET active_channel = ? WHERE user_id = ?",
            (channel_db_id, user_id),
        ) > 0

        if result:
            await internal_cache.invalidate(f"user_{user_id}")
            await internal_cache.invalidate(
                f"channel_info_{channel_db_id}"
            )
            await internal_cache.invalidate(f"start_data_{user_id}")
            if CACHE_AVAILABLE:
                await invalidate_user_cache(user_id)
                await channels_cache.invalidate(user_id)
        return result

    async def get_user_channels(self, user_id: int) -> List[Dict]:
        from database import internal_cache, CACHE_AVAILABLE
        from database import channels_cache

        if CACHE_AVAILABLE:
            cached = await channels_cache.get(user_id)
            if cached is not None:
                return cached
        cached = await internal_cache.get(f"channels_{user_id}")
        if cached is not None:
            return cached

        if await self._has_removed_at_column():
            channels = await self.fetchall(
                "SELECT id, channel_id, channel_name, banned, created_at "
                "FROM user_channels WHERE user_id = ? "
                "AND removed_at IS NULL "
                "ORDER BY created_at DESC",
                (user_id,),
            )
        else:
            channels = await self.fetchall(
                "SELECT id, channel_id, channel_name, banned, created_at "
                "FROM user_channels WHERE user_id = ? "
                "ORDER BY created_at DESC",
                (user_id,),
            )

        await internal_cache.set(f"channels_{user_id}", channels)
        if CACHE_AVAILABLE:
            await channels_cache.set(user_id, channels)
        return channels

    async def get_channel_info(
        self, user_id: int, channel_db_id: int
    ) -> Optional[Dict]:
        from database import internal_cache, CACHE_AVAILABLE
        from database import channels_cache

        if CACHE_AVAILABLE:
            cached = await channels_cache.get_channel_info(channel_db_id)
            if cached is not None:
                return cached
        cached = await internal_cache.get(
            f"channel_info_{channel_db_id}"
        )
        if cached is not None:
            return cached

        if await self._has_removed_at_column():
            result = await self.fetchone(
                "SELECT * FROM user_channels "
                "WHERE id = ? AND user_id = ? AND removed_at IS NULL",
                (channel_db_id, user_id),
            )
        else:
            result = await self.fetchone(
                "SELECT * FROM user_channels "
                "WHERE id = ? AND user_id = ?",
                (channel_db_id, user_id),
            )

        if result:
            await internal_cache.set(
                f"channel_info_{channel_db_id}", result
            )
            if CACHE_AVAILABLE:
                await channels_cache.set_channel_info(
                    channel_db_id, result
                )
        return result

    async def get_channel_stats(
        self, user_id: int, channel_db_id: int
    ) -> Dict:
        # ✅ v7.5.25 FIX-3: احترام removed_at
        if await self._has_removed_at_column():
            exists = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id = ? AND user_id = ? AND removed_at IS NULL",
                (channel_db_id, user_id),
            )
        else:
            exists = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id = ? AND user_id = ?",
                (channel_db_id, user_id),
            )
        if not exists:
            return {"total": 0, "published": 0, "unpublished": 0}

        total = await self.fetchval(
            "SELECT COUNT(*) FROM posts WHERE channel_db_id = ?",
            (channel_db_id,), default=0,
        )
        published = await self.fetchval(
            "SELECT COUNT(*) FROM posts "
            "WHERE channel_db_id = ? AND published = 1",
            (channel_db_id,), default=0,
        )
        return {
            "total": total,
            "published": published,
            "unpublished": total - published,
        }

    async def get_unpublished_posts_count(
        self, user_id: int, channel_db_id: int
    ) -> int:
        if await self._has_removed_at_column():
            owner = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id=? AND user_id=? AND removed_at IS NULL",
                (channel_db_id, user_id), default=0,
            )
        else:
            owner = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id=? AND user_id=?",
                (channel_db_id, user_id), default=0,
            )
        if not owner:
            return 0
        return await self.fetchval(
            "SELECT COUNT(*) FROM posts "
            "WHERE channel_db_id=? AND published=0",
            (channel_db_id,), default=0,
        )

    async def get_channel_by_user(
        self, user_id: int, channel_id: int
    ) -> Optional[Dict]:
        """
        جلب قناة عبر Telegram channel_id (المُعرّف الرقمي للقناة).

        ⚠️ v7.5.27: لا تُفلتر removed_at بشكل مقصود — لأن هذه الدالة
        تُستخدم في منطق الاسترجاع (add_channel).
        """
        return await self.fetchone(
            "SELECT * FROM user_channels "
            "WHERE user_id = ? AND channel_id = ?",
            (user_id, channel_id),
        )

    async def get_channel_by_id(
        self, user_id: int, channel_db_id: int
    ) -> Optional[Dict]:
        """
        🔴 FIX-J1 (v7.5.29): جلب القناة عبر id الداخلي (user_channels.id).

        السبب: هذه الدالة كانت نسخة عمياء من get_channel_by_user،
        تستعلم عن channel_id (تليجرام) بدل id (الداخلي).
        المستدعون (مثل handlers_channels_list._render_channel_info)
        يمرّرون ch_db_id (id الداخلي) → الاستعلام يفشل دائماً.

        ⚠️ للاستعلام عن Telegram channel_id استخدم
        get_channel_by_user.
        """
        if await self._has_removed_at_column():
            return await self.fetchone(
                "SELECT * FROM user_channels "
                "WHERE id = ? AND user_id = ? AND removed_at IS NULL",
                (channel_db_id, user_id),
            )
        return await self.fetchone(
            "SELECT * FROM user_channels "
            "WHERE id = ? AND user_id = ?",
            (channel_db_id, user_id),
        )

    async def delete_channel(
        self, user_id: int, channel_db_id: int
    ) -> bool:
        from database import internal_cache, CACHE_AVAILABLE
        from database import invalidate_user_cache, channels_cache
        from database import posts_cache

        try:
            async with self.transaction() as conn:
                from database import DB_TYPE
                if DB_TYPE == "sqlite":
                    await self._execute_with_conn(
                        conn,
                        "UPDATE user_channels SET id = id "
                        "WHERE id = ? AND user_id = ?",
                        channel_db_id, user_id,
                    )
                    channel_exists = await self._fetchval_with_conn(
                        conn,
                        "SELECT 1 FROM user_channels "
                        "WHERE id = ? AND user_id = ?",
                        channel_db_id, user_id,
                    )
                else:
                    channel_exists = await self._fetchval_with_conn(
                        conn,
                        "SELECT id FROM user_channels "
                        "WHERE id = ? AND user_id = ? FOR UPDATE",
                        channel_db_id, user_id,
                    )
                if not channel_exists:
                    return False
                active_claims = await self._fetchval_with_conn(
                    conn,
                    "SELECT COUNT(*) FROM posts "
                    "WHERE channel_db_id = ? AND published = 2",
                    channel_db_id,
                    default=0,
                )
                if int(active_claims or 0) > 0:
                    logger.warning(
                        "CHANNEL-DELETE-BLOCKED channel=%s active_publish_claims=%s",
                        channel_db_id, active_claims,
                    )
                    return False

                current_active = await self._fetchval_with_conn(
                    conn,
                    "SELECT active_channel FROM users "
                    "WHERE user_id = ?",
                    user_id,
                )
                was_active = False
                if current_active is not None:
                    try:
                        was_active = (
                            int(current_active) == int(channel_db_id)
                        )
                    except (TypeError, ValueError):
                        was_active = False

                deleted = await self._execute_with_conn(
                    conn,
                    "DELETE FROM user_channels "
                    "WHERE id = ? AND user_id = ?",
                    channel_db_id, user_id,
                )
                if deleted <= 0:
                    return False

                # ✅ v7.5.25 FIX-2: تنظيف صريح للجداول المرتبطة
                try:
                    await self._execute_with_conn(
                        conn,
                        "DELETE FROM schedule WHERE channel_db_id = ?",
                        channel_db_id,
                    )
                except Exception as _e:
                    logger.debug(
                        f"delete_channel: تنظيف schedule فشل "
                        f"(محتمل CASCADE): {_e}"
                    )
                try:
                    await self._execute_with_conn(
                        conn,
                        "DELETE FROM last_publish WHERE channel_db_id = ?",
                        channel_db_id,
                    )
                except Exception as _e:
                    logger.debug(
                        f"delete_channel: تنظيف last_publish فشل "
                        f"(محتمل CASCADE): {_e}"
                    )
                try:
                    await self._execute_with_conn(
                        conn,
                        "DELETE FROM posts WHERE channel_db_id = ?",
                        channel_db_id,
                    )
                except Exception as _e:
                    logger.debug(
                        f"delete_channel: تنظيف posts فشل "
                        f"(محتمل CASCADE): {_e}"
                    )

                if was_active:
                    if await self._has_removed_at_column():
                        next_row = await self._fetchone_with_conn(
                            conn,
                            "SELECT id, channel_name FROM user_channels "
                            "WHERE user_id = ? AND banned = 0 "
                            "AND removed_at IS NULL "
                            "ORDER BY created_at DESC LIMIT 1",
                            user_id,
                        )
                    else:
                        next_row = await self._fetchone_with_conn(
                            conn,
                            "SELECT id, channel_name FROM user_channels "
                            "WHERE user_id = ? AND banned = 0 "
                            "ORDER BY created_at DESC LIMIT 1",
                            user_id,
                        )
                    new_active_id = (
                        next_row["id"] if next_row else None
                    )

                    await self._execute_with_conn(
                        conn,
                        "UPDATE users SET active_channel = ? "
                        "WHERE user_id = ?",
                        new_active_id, user_id,
                    )

                    if new_active_id:
                        new_name = (
                            next_row.get("channel_name")
                            if isinstance(next_row, dict)
                            else None
                        ) or f"#{new_active_id}"
                        logger.info(
                            f"🔄 المستخدم {user_id}: حذف القناة "
                            f"النشطة {channel_db_id} → تحويل "
                            f"تلقائي إلى '{new_name}' "
                            f"(id={new_active_id})"
                        )
                    else:
                        logger.info(
                            f"🔄 المستخدم {user_id}: حذف آخر "
                            f"قناة نشطة → active_channel = NULL"
                        )
                else:
                    await self._execute_with_conn(
                        conn,
                        "UPDATE users SET active_channel = NULL "
                        "WHERE user_id = ? AND active_channel = ?",
                        user_id, channel_db_id,
                    )

                await internal_cache.invalidate(f"user_{user_id}")
                await internal_cache.invalidate(f"channels_{user_id}")
                await internal_cache.invalidate(
                    f"channel_info_{channel_db_id}"
                )
                await internal_cache.invalidate(
                    f"start_data_{user_id}"
                )
                await internal_cache.invalidate(f"user_{user_id}_True")
                await internal_cache.invalidate(f"user_{user_id}_False")

                if CACHE_AVAILABLE:
                    await invalidate_user_cache(user_id)
                    await channels_cache.invalidate(user_id)
                    try:
                        await posts_cache.invalidate(channel_db_id)
                    except Exception:
                        pass

                return True
        except Exception as e:
            logger.error(
                f"❌ Error in delete_channel: {e}", exc_info=True
            )
            return False

    # ═════════════════════════════════════════════════════════════════
    #          ✅ v7.5.23: دوال Soft Delete
    # ═════════════════════════════════════════════════════════════════

    async def soft_delete_channel(
        self, channel_db_id: int, reason: str = "unknown",
    ) -> bool:
        if not await self._has_removed_at_column():
            logger.warning(
                "⚠️ soft_delete_channel: العمود removed_at غير موجود"
            )
            return False

        if not channel_db_id:
            return False

        try:
            from database import TimeUtils

            result = await self.execute(
                "UPDATE user_channels "
                "SET removed_at = ?, removal_reason = ? "
                "WHERE id = ? AND removed_at IS NULL",
                (TimeUtils.utc_now(), reason, channel_db_id),
            )

            if isinstance(result, int) and result > 0:
                logger.info(
                    f"📌 Soft delete: القناة {channel_db_id} "
                    f"(reason={reason})"
                )
                return True

            return False

        except Exception as e:
            logger.error(
                f"❌ soft_delete_channel({channel_db_id}): "
                f"{type(e).__name__}: {e}"
            )
            return False

    async def restore_channel(self, channel_db_id: int) -> bool:
        if not await self._has_removed_at_column():
            return False

        if not channel_db_id:
            return False

        try:
            result = await self.execute(
                "UPDATE user_channels "
                "SET removed_at = NULL, removal_reason = NULL "
                "WHERE id = ? AND removed_at IS NOT NULL",
                (channel_db_id,),
            )

            if isinstance(result, int) and result > 0:
                logger.info(
                    f"♻️ استُرجعت القناة {channel_db_id}"
                )
                return True

            return False

        except Exception as e:
            logger.error(
                f"❌ restore_channel({channel_db_id}): "
                f"{type(e).__name__}: {e}"
            )
            return False

    async def get_removed_channels(
        self, user_id: int, limit: int = 50
    ) -> List[Dict]:
        if not await self._has_removed_at_column():
            return []

        try:
            return await self.fetchall(
                "SELECT id, channel_id, channel_name, "
                "       removed_at, removal_reason "
                "FROM user_channels "
                "WHERE user_id = ? AND removed_at IS NOT NULL "
                "ORDER BY removed_at DESC LIMIT ?",
                (user_id, limit),
            )
        except Exception as e:
            logger.error(f"❌ get_removed_channels: {e}")
            return []

    async def hard_delete_removed_channels_before(
        self, cutoff_dt
    ) -> int:
        if not await self._has_removed_at_column():
            return 0

        from database import DB_TYPE
        deleted_total = 0
        try:
            async with self.transaction() as conn:
                if DB_TYPE == "sqlite":
                    # Reserve the SQLite writer before reading candidates.
                    await self._execute_with_conn(
                        conn,
                        "UPDATE user_channels SET id = id "
                        "WHERE removed_at IS NOT NULL AND removed_at < ?",
                        cutoff_dt,
                    )
                    rows = await self._fetchall_with_conn(
                        conn,
                        "SELECT id FROM user_channels "
                        "WHERE removed_at IS NOT NULL AND removed_at < ?",
                        cutoff_dt,
                    )
                else:
                    rows = await self._fetchall_with_conn(
                        conn,
                        "SELECT id FROM user_channels "
                        "WHERE removed_at IS NOT NULL AND removed_at < ? "
                        "FOR UPDATE",
                        cutoff_dt,
                    )

                for row in rows or []:
                    if isinstance(row, dict):
                        channel_id = row.get("id")
                    else:
                        try:
                            channel_id = row["id"]
                        except (KeyError, TypeError, IndexError):
                            channel_id = row[0]
                    active_claims = await self._fetchval_with_conn(
                        conn,
                        "SELECT COUNT(*) FROM posts "
                        "WHERE channel_db_id = ? AND published = 2",
                        channel_id,
                        default=0,
                    )
                    if int(active_claims or 0) > 0:
                        logger.warning(
                            "REMOVED-CHANNEL-DELETE-SKIPPED channel=%s "
                            "active_publish_claims=%s",
                            channel_id, active_claims,
                        )
                        continue

                    deleted = await self._execute_with_conn(
                        conn,
                        "DELETE FROM user_channels "
                        "WHERE id = ? AND removed_at IS NOT NULL "
                        "AND removed_at < ? "
                        "AND NOT EXISTS ("
                        "SELECT 1 FROM posts p "
                        "WHERE p.channel_db_id = user_channels.id "
                        "AND p.published = 2)",
                        channel_id, cutoff_dt,
                    )
                    deleted_total += max(0, int(deleted or 0))

            if deleted_total:
                logger.info(
                    "🧹 حذف نهائي: %d قناة مهجورة (مُزالة قبل %s)",
                    deleted_total, cutoff_dt,
                )
            return deleted_total

        except Exception as e:
            logger.error(
                "❌ hard_delete_removed_channels_before: %s",
                e, exc_info=True,
            )
            return 0

    async def is_channel_owner(
        self, user_id: int, channel_db_id: int
    ) -> bool:
        if await self._has_removed_at_column():
            result = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id = ? AND user_id = ? "
                "AND removed_at IS NULL",
                (channel_db_id, user_id),
            )
        else:
            result = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id = ? AND user_id = ?",
                (channel_db_id, user_id),
            )
        return result is not None

    async def count_user_posts(
        self, user_id: int, channel_db_id: int
    ) -> int:
        """
        عدد منشورات القناة (مع فحص الملكية).
        ✅ v7.5.25 FIX-4: كانت user_id مُهمَلة تماماً.
        """
        if await self._has_removed_at_column():
            owner = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id = ? AND user_id = ? "
                "AND removed_at IS NULL",
                (channel_db_id, user_id), default=0,
            )
        else:
            owner = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id = ? AND user_id = ?",
                (channel_db_id, user_id), default=0,
            )
        if not owner:
            return 0
        return await self.fetchval(
            "SELECT COUNT(*) FROM posts WHERE channel_db_id = ?",
            (channel_db_id,), default=0,
        )

    # ═════════════════════════════════════════════════════════════════
    #                    📝 دوال المنشورات
    # ═════════════════════════════════════════════════════════════════

    # 🆕 v7.5.28 FIX-NEW-1 + 🆕 v7.5.30 FIX-PD-1 + 🆕 v7.5.31 FIX-PD-2
    async def add_post(
        self,
        user_id: int,
        channel_db_id: int,
        text: str = "",
        media_type: Optional[str] = None,
        media_file_id: Optional[str] = None,
    ) -> Optional[int]:
        """
        🆕 v7.5.28 FIX-NEW-1: إضافة منشور واحد.

        🆕 v7.5.30 FIX-PD-1 + 🆕 v7.5.31 FIX-PD-2:
            _fire_publish_trigger يُستدعى **بعد** انتهاء transaction
            (بعد commit). السبب: trigger_auto_publish قد يقرأ DB
            (غير موثّق) → لو داخل tx، قد لا يرى الصف الجديد (snapshot
            قبل commit) → لا يُنشر.

        Args:
            user_id: معرّف المستخدم (المالك)
            channel_db_id: معرّف القناة الداخلي (user_channels.id)
            text: نص المنشور
            media_type: نوع الوسيط
            media_file_id: معرّف الملف في تلغرام

        Returns:
            post_id (int) عند النجاح
            None عند الفشل
        """
        from database import USE_POSTGRES, USE_MYSQL, TimeUtils
        from database import internal_cache, CACHE_AVAILABLE
        from database import invalidate_user_cache, posts_cache
        from database import channels_cache

        post_id: Optional[int] = None

        try:
            # ─── تطبيع ───
            text = text or ""
            if self._max_post_text_length > 0:
                text = text[: self._max_post_text_length]
            else:
                text = text[:4096]

            media_type = media_type or ""
            media_file_id = media_file_id or ""

            # ─── التحقق من وجود محتوى ───
            if not text and not media_file_id:
                logger.debug(
                    f"add_post: لا نص ولا وسائط "
                    f"(user={user_id}, ch={channel_db_id})"
                )
                return None

            is_dev = self._is_dev_user(user_id)
            has_removed = await self._has_removed_at_column()

            async with await self._get_user_lock(user_id):
                async with self.transaction() as conn:
                    # ─── 1) فحص الملكية ───
                    if has_removed:
                        row = await self._fetchone_with_conn(
                            conn,
                            "SELECT 1 FROM user_channels "
                            "WHERE id = ? AND user_id = ? "
                            "AND banned = 0 AND removed_at IS NULL",
                            channel_db_id, user_id,
                        )
                    else:
                        row = await self._fetchone_with_conn(
                            conn,
                            "SELECT 1 FROM user_channels "
                            "WHERE id = ? AND user_id = ? AND banned = 0",
                            channel_db_id, user_id,
                        )
                    if not row:
                        logger.debug(
                            f"add_post: القناة {channel_db_id} "
                            f"غير متاحة للمستخدم {user_id}"
                        )
                        return None

                    # ─── 2) فحص الحد الأقصى ───
                    if is_dev:
                        max_posts = 10**9
                    else:
                        if USE_POSTGRES:
                            plan_row = await self._fetchone_with_conn(
                                conn,
                                """SELECT (SELECT max_posts FROM subscriptions s JOIN plans p ON s.plan_id = p.id
                                          WHERE s.user_id = $1 AND s.status = 'active' AND s.end_date > $2
                                          ORDER BY p.max_channels DESC, p.max_posts DESC, s.end_date DESC LIMIT 1) as max_posts,
                                          (SELECT COUNT(*) FROM posts WHERE channel_db_id = $3 AND published = 0) as cnt""",
                                user_id, TimeUtils.utc_now(),
                                channel_db_id,
                            )
                        elif USE_MYSQL:
                            plan_row = await self._fetchone_with_conn(
                                conn,
                                """SELECT (SELECT max_posts FROM subscriptions s JOIN plans p ON s.plan_id = p.id
                                          WHERE s.user_id = %s AND s.status = 'active' AND s.end_date > %s
                                          ORDER BY p.max_channels DESC, p.max_posts DESC, s.end_date DESC LIMIT 1) as max_posts,
                                          (SELECT COUNT(*) FROM posts WHERE channel_db_id = %s AND published = 0) as cnt""",
                                user_id, TimeUtils.sql_iso(),
                                channel_db_id,
                            )
                        else:
                            plan_row = await self._fetchone_with_conn(
                                conn,
                                """SELECT (SELECT max_posts FROM subscriptions s JOIN plans p ON s.plan_id = p.id
                                          WHERE s.user_id = ? AND s.status = 'active' AND s.end_date > ?
                                          ORDER BY p.max_channels DESC, p.max_posts DESC, s.end_date DESC LIMIT 1) as max_posts,
                                          (SELECT COUNT(*) FROM posts WHERE channel_db_id = ? AND published = 0) as cnt""",
                                user_id, TimeUtils.sql_iso(),
                                channel_db_id,
                            )
                        if not plan_row:
                            return None
                        max_posts = plan_row["max_posts"] or 0
                        current_count = plan_row["cnt"] or 0
                        if current_count >= max_posts:
                            logger.warning(
                                f"⚠️ add_post: المستخدم {user_id} "
                                f"وصل الحد الأقصى للمنشورات "
                                f"({current_count}/{max_posts})"
                            )
                            return None

                    # ─── 3) فحص وجود text_hash ───
                    # 🟡 v7.5.31 FIX-TEXT-HASH-GUARD: helper آمن
                    has_text_hash = (
                        await self._safe_ensure_text_hash_column(conn)
                    )

                    # ─── 4) فحص التكرار ───
                    if has_text_hash:
                        text_hash = self._compute_text_hash(text)
                        exists = await self._fetchone_with_conn(
                            conn,
                            "SELECT 1 FROM posts "
                            "WHERE channel_db_id = ? "
                            "AND text_hash = ? "
                            "AND media_type = ? "
                            "AND media_file_id = ? LIMIT 1",
                            channel_db_id, text_hash,
                            media_type, media_file_id,
                        )
                    else:
                        exists = await self._fetchone_with_conn(
                            conn,
                            "SELECT 1 FROM posts "
                            "WHERE channel_db_id = ? "
                            "AND text = ? "
                            "AND media_type = ? "
                            "AND media_file_id = ? LIMIT 1",
                            channel_db_id, text,
                            media_type, media_file_id,
                        )
                    if exists:
                        logger.info(
                            f"ℹ️ add_post: منشور مكرر "
                            f"(ch={channel_db_id}, text_len={len(text)})"
                        )
                        return None

                    # ─── 5) INSERT (مع RETURNING id) ───
                    now = TimeUtils.utc_now()

                    if USE_POSTGRES:
                        if has_text_hash:
                            row = await self._fetchone_with_conn(
                                conn,
                                "INSERT INTO posts "
                                "(channel_db_id, text, text_hash, "
                                "media_type, media_file_id, created_at) "
                                "VALUES ($1, $2, $3, $4, $5, $6) "
                                "RETURNING id",
                                channel_db_id, text, text_hash,
                                media_type, media_file_id, now,
                            )
                        else:
                            row = await self._fetchone_with_conn(
                                conn,
                                "INSERT INTO posts "
                                "(channel_db_id, text, "
                                "media_type, media_file_id, created_at) "
                                "VALUES ($1, $2, $3, $4, $5) "
                                "RETURNING id",
                                channel_db_id, text,
                                media_type, media_file_id, now,
                            )
                        post_id = row["id"] if row else None

                    elif USE_MYSQL:
                        cursor = await conn.cursor()
                        try:
                            if has_text_hash:
                                await cursor.execute(
                                    "INSERT INTO posts "
                                    "(channel_db_id, text, text_hash, "
                                    "media_type, media_file_id, created_at) "
                                    "VALUES (%s, %s, %s, %s, %s, %s)",
                                    (channel_db_id, text, text_hash,
                                     media_type, media_file_id,
                                     now.strftime("%Y-%m-%d %H:%M:%S")),
                                )
                            else:
                                await cursor.execute(
                                    "INSERT INTO posts "
                                    "(channel_db_id, text, "
                                    "media_type, media_file_id, created_at) "
                                    "VALUES (%s, %s, %s, %s, %s)",
                                    (channel_db_id, text,
                                     media_type, media_file_id,
                                     now.strftime("%Y-%m-%d %H:%M:%S")),
                                )
                            post_id = cursor.lastrowid
                        finally:
                            await cursor.close()

                    else:
                        # SQLite
                        if has_text_hash:
                            cursor = await conn.execute(
                                "INSERT INTO posts "
                                "(channel_db_id, text, text_hash, "
                                "media_type, media_file_id, created_at) "
                                "VALUES (?,?,?,?,?,?)",
                                (channel_db_id, text, text_hash,
                                 media_type, media_file_id,
                                 now.strftime("%Y-%m-%d %H:%M:%S")),
                            )
                        else:
                            cursor = await conn.execute(
                                "INSERT INTO posts "
                                "(channel_db_id, text, "
                                "media_type, media_file_id, created_at) "
                                "VALUES (?,?,?,?,?)",
                                (channel_db_id, text,
                                 media_type, media_file_id,
                                 now.strftime("%Y-%m-%d %H:%M:%S")),
                            )
                        post_id = cursor.lastrowid

                    # ─── 6) إبطال الكاش (داخل tx — لا DB access) ───
                    if post_id:
                        await internal_cache.invalidate(
                            f"user_{user_id}"
                        )
                        await internal_cache.invalidate(
                            f"channel_info_{channel_db_id}"
                        )
                        await internal_cache.invalidate(
                            f"start_data_{user_id}"
                        )
                        if CACHE_AVAILABLE:
                            await invalidate_user_cache(user_id)
                            try:
                                await posts_cache.invalidate(
                                    channel_db_id)
                            except Exception:
                                pass
                            try:
                                await channels_cache.invalidate(user_id)
                            except Exception:
                                pass

                    logger.info(
                        f"✅ add_post: post_id={post_id} "
                        f"(user={user_id}, ch={channel_db_id}, "
                        f"media={media_type or 'text'})"
                    )

                # 🟢 v7.5.31 FIX-PD-2: خارج transaction (بعد commit)
                if post_id:
                    _fire_publish_trigger("add_post")

            return post_id

        except Exception as e:
            logger.error(
                f"❌ Error in add_post: {e}", exc_info=True
            )
            return None

    async def add_posts(
        self, user_id: int, channel_db_id: int,
        posts: List[Tuple[str, str, str]]
    ) -> int:
        """
        إضافة منشورات للقناة (دفعة).

        ⚠️ v7.5.28 FIX-NEW-3: هذه الدالة للدفعات فقط.
        لحفظ منشور واحد من معالج رسالة، استخدم add_post() (المفرد).

        🆕 v7.5.30 FIX-PD-1 + 🆕 v7.5.31 FIX-PD-2:
            _fire_publish_trigger يُستدعى **بعد** انتهاء transaction
            (بعد commit). السبب: نفس مشكلة add_post.

        ✅ v7.5.24 DEV-FIX-2: تجاوز فحص max_posts للمطور/المالك.
        ✅ v7.5.25 FIX-5: للمطور — current_count الحقيقي.
        ✅ v7.5.27 GAP-1: فحص removed_at IS NULL في الملكية.
        """
        from database import USE_POSTGRES, USE_MYSQL, TimeUtils
        from database import internal_cache, CACHE_AVAILABLE
        from database import invalidate_user_cache, posts_cache
        from database import channels_cache

        total = 0

        try:
            if not posts:
                return 0

            is_dev = self._is_dev_user(user_id)
            has_removed = await self._has_removed_at_column()

            async with await self._get_user_lock(user_id):
                async with self.transaction() as conn:
                    # ─── 1) فحص الملكية ───
                    if has_removed:
                        row = await self._fetchone_with_conn(
                            conn,
                            "SELECT 1 FROM user_channels "
                            "WHERE id = ? AND user_id = ? "
                            "AND banned = 0 AND removed_at IS NULL",
                            channel_db_id, user_id,
                        )
                    else:
                        row = await self._fetchone_with_conn(
                            conn,
                            "SELECT 1 FROM user_channels "
                            "WHERE id = ? AND user_id = ? AND banned = 0",
                            channel_db_id, user_id,
                        )
                    if not row:
                        logger.debug(
                            f"add_posts: القناة {channel_db_id} "
                            f"غير متاحة للمستخدم {user_id} "
                            f"(ملكية/حظر/soft-delete)"
                        )
                        return 0

                    # ─── 2) فحص حدود الباقة ───
                    if is_dev:
                        max_posts = 10**9
                        current_count = await self._fetchval_with_conn(
                            conn,
                            "SELECT COUNT(*) FROM posts "
                            "WHERE channel_db_id = ? AND published = 0",
                            channel_db_id,
                            default=0,
                        )
                        # 🟡 v7.5.31 FIX-TEXT-HASH-GUARD
                        has_text_hash = (
                            await self._safe_ensure_text_hash_column(conn)
                        )
                    else:
                        if USE_POSTGRES:
                            plan_row = await self._fetchone_with_conn(
                                conn,
                                """SELECT (SELECT max_posts FROM subscriptions s JOIN plans p ON s.plan_id = p.id
                                          WHERE s.user_id = $1 AND s.status = 'active' AND s.end_date > $2
                                          ORDER BY p.max_channels DESC, p.max_posts DESC, s.end_date DESC LIMIT 1) as max_posts,
                                          (SELECT COUNT(*) FROM posts WHERE channel_db_id = $3 AND published = 0) as cnt""",
                                user_id, TimeUtils.utc_now(),
                                channel_db_id,
                            )
                        elif USE_MYSQL:
                            plan_row = await self._fetchone_with_conn(
                                conn,
                                """SELECT (SELECT max_posts FROM subscriptions s JOIN plans p ON s.plan_id = p.id
                                          WHERE s.user_id = %s AND s.status = 'active' AND s.end_date > %s
                                          ORDER BY p.max_channels DESC, p.max_posts DESC, s.end_date DESC LIMIT 1) as max_posts,
                                          (SELECT COUNT(*) FROM posts WHERE channel_db_id = %s AND published = 0) as cnt""",
                                user_id, TimeUtils.sql_iso(),
                                channel_db_id,
                            )
                        else:
                            plan_row = await self._fetchone_with_conn(
                                conn,
                                """SELECT (SELECT max_posts FROM subscriptions s JOIN plans p ON s.plan_id = p.id
                                          WHERE s.user_id = ? AND s.status = 'active' AND s.end_date > ?
                                          ORDER BY p.max_channels DESC, p.max_posts DESC, s.end_date DESC LIMIT 1) as max_posts,
                                          (SELECT COUNT(*) FROM posts WHERE channel_db_id = ? AND published = 0) as cnt""",
                                user_id, TimeUtils.sql_iso(),
                                channel_db_id,
                            )
                        if not plan_row:
                            return 0
                        max_posts = plan_row["max_posts"] or 0
                        current_count = plan_row["cnt"] or 0
                        # 🟡 v7.5.31 FIX-TEXT-HASH-GUARD
                        has_text_hash = (
                            await self._safe_ensure_text_hash_column(conn)
                        )

                    # ─── 3) إزالة التكرار المحلي ───
                    unique_posts = []
                    seen_local = set()
                    for t, m, f in posts:
                        text = t or ""
                        if self._max_post_text_length > 0:
                            text = text[: self._max_post_text_length]
                        key = (text, m or "", f or "")
                        if key not in seen_local:
                            seen_local.add(key)
                            unique_posts.append((text, m, f))

                    # ─── 4) إزالة التكرار في DB ───
                    final_posts = []
                    for t, m, f in unique_posts:
                        text_clean = (
                            (t or "")[:4096]
                            if self._max_post_text_length == 0
                            else (t or "")[: self._max_post_text_length]
                        )
                        media_type = m or ""
                        media_file_id = f or ""
                        if has_text_hash:
                            text_hash = self._compute_text_hash(text_clean)
                            exists = await self._fetchone_with_conn(
                                conn,
                                "SELECT 1 FROM posts "
                                "WHERE channel_db_id = ? "
                                "AND text_hash = ? "
                                "AND media_type = ? "
                                "AND media_file_id = ? LIMIT 1",
                                channel_db_id, text_hash,
                                media_type, media_file_id,
                            )
                        else:
                            exists = await self._fetchone_with_conn(
                                conn,
                                "SELECT 1 FROM posts "
                                "WHERE channel_db_id = ? "
                                "AND text = ? "
                                "AND media_type = ? "
                                "AND media_file_id = ? LIMIT 1",
                                channel_db_id, text_clean,
                                media_type, media_file_id,
                            )
                        if not exists:
                            final_posts.append((t, m, f))

                    if not final_posts:
                        return 0

                    # ─── 5) قص إذا تجاوز الحد ───
                    if current_count + len(final_posts) > max_posts:
                        allowed = max(0, max_posts - current_count)
                        if allowed == 0:
                            return 0
                        final_posts = final_posts[:allowed]

                    # ─── 6) إدراج بدفعات ───
                    batch_size = self._posts_batch_size
                    for i in range(0, len(final_posts), batch_size):
                        batch = final_posts[i : i + batch_size]
                        vals = []
                        for t, m, f in batch:
                            text = t or ""
                            if self._max_post_text_length > 0:
                                text = text[
                                    : self._max_post_text_length
                                ]
                            if has_text_hash:
                                text_hash = self._compute_text_hash(
                                    text
                                )
                                vals.append((
                                    channel_db_id, text, text_hash,
                                    m, f, TimeUtils.utc_now(),
                                ))
                            else:
                                vals.append((
                                    channel_db_id, text,
                                    m, f, TimeUtils.utc_now(),
                                ))

                        if has_text_hash:
                            inserted = await self._executemany_with_conn(
                                conn,
                                "INSERT INTO posts "
                                "(channel_db_id, text, text_hash, "
                                "media_type, media_file_id, created_at) "
                                "VALUES (?, ?, ?, ?, ?, ?)",
                                vals,
                            )
                        else:
                            inserted = await self._executemany_with_conn(
                                conn,
                                "INSERT INTO posts "
                                "(channel_db_id, text, "
                                "media_type, media_file_id, created_at) "
                                "VALUES (?, ?, ?, ?, ?)",
                                vals,
                            )
                        total += inserted

                    # ─── 7) إبطال الكاش (داخل tx — لا DB access) ───
                    if total > 0:
                        await internal_cache.invalidate(
                            f"user_{user_id}"
                        )
                        await internal_cache.invalidate(
                            f"channel_info_{channel_db_id}"
                        )
                        await internal_cache.invalidate(
                            f"start_data_{user_id}"
                        )
                        if CACHE_AVAILABLE:
                            await invalidate_user_cache(user_id)
                            await posts_cache.invalidate(channel_db_id)
                            await channels_cache.invalidate(user_id)

                # 🟢 v7.5.31 FIX-PD-2: خارج transaction (بعد commit)
                if total > 0:
                    _fire_publish_trigger("add_posts")

            return total
        except Exception as e:
            logger.error(
                f"❌ Error in add_posts: {e}", exc_info=True
            )
            return 0

    async def get_next_post(
        self, channel_db_id: int, *, require_due_schedule: bool = False
    ) -> Tuple[Optional[Dict], bool]:
        """
        جلب المنشور التالي للنشر.

        Returns:
            (post_dict, was_recycled)
        """
        # The next-post cache is process-local and can be stale when
        # another worker/instance publishes or removes the same row.
        # Always validate eligibility against the database before returning.
        from database import CACHE_AVAILABLE, posts_cache, TimeUtils

        async with await self._get_channel_lock(channel_db_id):
            if require_due_schedule:
                schedule_due = await self.fetchval(
                    "SELECT 1 FROM user_channels uc "
                    "LEFT JOIN schedule s ON s.channel_db_id = uc.id "
                    "WHERE uc.id = ? "
                    "AND (s.next_publish_date IS NULL "
                    "OR s.next_publish_date <= ?)",
                    (channel_db_id, TimeUtils.utc_now()), default=0,
                )
                if not schedule_due:
                    logger.info(
                        "AUTO-PUBLISH-DEFERRED channel=%s; "
                        "cached due-channel entry is stale",
                        channel_db_id,
                    )
                    return None, False

            post_row = await self.fetchone(
                """SELECT p.id, p.text, p.media_type,
                          p.media_file_id, p.fail_count,
                          (SELECT s.next_publish_date FROM schedule s
                           WHERE s.channel_db_id = p.channel_db_id)
                              AS publish_schedule_marker
                   FROM posts p
                   WHERE p.channel_db_id = ? AND p.published = 0
                     AND (p.fail_count IS NULL OR p.fail_count < 3)
                   ORDER BY p.id ASC LIMIT 1""",
                (channel_db_id,),
            )
            if post_row:
                return post_row, False

            # ✅ v7.5.25 FIX-6: default=0
            auto_recycle = await self.fetchval(
                """SELECT u.auto_recycle FROM users u
                   JOIN user_channels uc ON u.user_id = uc.user_id
                   WHERE uc.id = ?""",
                (channel_db_id,), default=0,
            )
            if auto_recycle != 1:
                return None, False

            from database import DB_TYPE
            async with self.transaction() as conn:
                # Serialize recycle against claim and completion on the same
                # parent channel row, then inspect claims and update posts.
                if DB_TYPE == "sqlite":
                    await self._execute_with_conn(
                        conn,
                        "UPDATE user_channels SET id = id WHERE id = ?",
                        channel_db_id,
                    )
                    channel_exists = await self._fetchval_with_conn(
                        conn,
                        "SELECT 1 FROM user_channels WHERE id = ?",
                        channel_db_id,
                    )
                else:
                    channel_exists = await self._fetchval_with_conn(
                        conn,
                        "SELECT id FROM user_channels WHERE id = ? FOR UPDATE",
                        channel_db_id,
                    )
                if not channel_exists:
                    return None, False
                active_claims = await self._fetchval_with_conn(
                    conn,
                    "SELECT COUNT(*) FROM posts "
                    "WHERE channel_db_id = ? AND published = 2",
                    channel_db_id, default=0,
                )
                if int(active_claims or 0) > 0:
                    logger.info(
                        "AUTO-RECYCLE-DEFERRED channel=%s "
                        "active_publish_claims=%s",
                        channel_db_id, active_claims,
                    )
                    return None, False
                if require_due_schedule:
                    schedule_due = await self._fetchval_with_conn(
                        conn,
                        "SELECT 1 FROM user_channels uc "
                        "LEFT JOIN schedule s ON s.channel_db_id = uc.id "
                        "WHERE uc.id = ? "
                        "AND (s.next_publish_date IS NULL "
                        "OR s.next_publish_date <= ?)",
                        channel_db_id, TimeUtils.utc_now(), default=0,
                    )
                    if not schedule_due:
                        logger.info(
                            "AUTO-RECYCLE-DEFERRED channel=%s; "
                            "schedule advanced before recycle",
                            channel_db_id,
                        )
                        return None, False
                await self._execute_with_conn(
                    conn,
                    "UPDATE posts SET published = 0, "
                    "published_at = NULL, fail_count = 0 "
                    "WHERE channel_db_id = ? AND published = 1 "
                    "AND (fail_count IS NULL OR fail_count < 3)",
                    channel_db_id,
                )
            if CACHE_AVAILABLE:
                try:
                    await posts_cache.invalidate(channel_db_id)
                except TypeError:
                    await posts_cache.invalidate()

            post_row = await self.fetchone(
                """SELECT p.id, p.text, p.media_type,
                          p.media_file_id, p.fail_count
                   FROM posts p
                   WHERE p.channel_db_id = ? AND p.published = 0
                     AND (p.fail_count IS NULL OR p.fail_count < 3)
                   ORDER BY p.id ASC LIMIT 1""",
                (channel_db_id,),
            )
            if post_row:
                return post_row, True
            return None, False

    async def claim_post_for_publish(
        self, post_id: int, channel_db_id: int, *,
        require_due_schedule: bool = False,
        expected_schedule_marker=None,
        validate_schedule_marker: bool = False,
        return_claim_version: bool = False,
    ) -> bool | int:
        """Atomically claim a pending post before any Telegram API call.

        published=2 is an in-flight/ambiguous state. It is deliberately not
        reclaimed automatically: Telegram may have accepted a send whose
        response was lost, so an automatic lease expiry could duplicate it.
        """
        from database import DB_TYPE, TimeUtils

        has_removed_at = await self._has_removed_at_column()
        active_channel_filter = (
            " AND removed_at IS NULL" if has_removed_at else ""
        )
        # Serialize claim acquisition against channel deletion. SQLite's
        # transaction is deferred, so acquire its writer reservation with a
        # harmless parent-row update; PG/MySQL use a row-level FOR UPDATE.
        async with self.transaction() as conn:
            if DB_TYPE == "sqlite":
                await self._execute_with_conn(
                    conn,
                    "UPDATE user_channels SET id = id "
                    "WHERE id = ? AND banned = 0" + active_channel_filter,
                    channel_db_id,
                )
                channel_exists = await self._fetchval_with_conn(
                    conn,
                    "SELECT 1 FROM user_channels "
                    "WHERE id = ? AND banned = 0" + active_channel_filter,
                    channel_db_id,
                )
            else:
                channel_exists = await self._fetchval_with_conn(
                    conn,
                    "SELECT id FROM user_channels "
                    "WHERE id = ? AND banned = 0" + active_channel_filter
                    + " FOR UPDATE",
                    channel_db_id,
                )
            if not channel_exists:
                return False
            active_claims = await self._fetchval_with_conn(
                conn,
                "SELECT COUNT(*) FROM posts "
                "WHERE channel_db_id = ? AND published = 2",
                channel_db_id, default=0,
            )
            if int(active_claims or 0) > 0:
                logger.info(
                    "PUBLISH-CLAIM-REJECTED post=%s channel=%s; "
                    "another post is already in-flight",
                    post_id, channel_db_id,
                )
                return False
            if validate_schedule_marker:
                current_marker = await self._fetchval_with_conn(
                    conn,
                    "SELECT next_publish_date FROM schedule "
                    "WHERE channel_db_id = ?",
                    channel_db_id,
                )
                if current_marker != expected_schedule_marker:
                    logger.info(
                        "PUBLISH-CLAIM-REJECTED post=%s channel=%s; "
                        "stale selection schedule marker changed",
                        post_id, channel_db_id,
                    )
                    return False
            if require_due_schedule:
                from database import TimeUtils
                schedule_due = await self._fetchval_with_conn(
                    conn,
                    "SELECT 1 FROM user_channels uc "
                    "LEFT JOIN schedule s ON s.channel_db_id = uc.id "
                    "WHERE uc.id = ? "
                    "AND (s.next_publish_date IS NULL "
                    "OR s.next_publish_date <= ?)",
                    channel_db_id, TimeUtils.utc_now(), default=0,
                )
                if not schedule_due:
                    logger.info(
                        "PUBLISH-CLAIM-DEFERRED post=%s channel=%s; "
                        "schedule advanced before claim",
                        post_id, channel_db_id,
                    )
                    return False
            affected = await self._execute_with_conn(
                conn,
                "UPDATE posts SET published = 2, "
                "publish_claim_version = COALESCE(publish_claim_version, 0) + 1, "
                "publish_claimed_at = ?, "
                "publish_delivery_started = 0 "
                "WHERE id = ? AND channel_db_id = ? AND published = 0 "
                "AND (fail_count IS NULL OR fail_count < 3)",
                TimeUtils.utc_now(), post_id, channel_db_id,
            )
            claim_version = None
            if affected > 0 and return_claim_version:
                claim_version = await self._fetchval_with_conn(
                    conn,
                    "SELECT publish_claim_version FROM posts "
                    "WHERE id = ? AND channel_db_id = ? AND published = 2",
                    post_id, channel_db_id,
                )
                if claim_version is None:
                    logger.critical(
                        "PUBLISH-CLAIM-VERSION-MISSING post=%s channel=%s; "
                        "rolling back claim acquisition",
                        post_id, channel_db_id,
                    )
                    raise RuntimeError(
                        "publish claim version could not be confirmed"
                    )
        if affected <= 0:
            logger.info(
                "PUBLISH-CLAIM-REJECTED post=%s channel=%s; "
                "already claimed, completed, or no longer eligible",
                post_id, channel_db_id,
            )
            return False
        try:
            await self._invalidate_post_cache(post_id)
        except Exception as cache_error:
            # The durable claim has committed. Cache invalidation must not
            # turn that success into an apparent claim failure (which would
            # leave the post stuck without ever attempting delivery).
            logger.warning(
                "PUBLISH-CLAIM-CACHE-INVALIDATE-FAILED post=%s error=%s",
                post_id, cache_error, exc_info=True,
            )
        logger.info(
            "PUBLISH-CLAIM-ACQUIRED post=%s channel=%s version=%s",
            post_id, channel_db_id,
            claim_version if return_claim_version else "hidden",
        )
        if return_claim_version:
            try:
                return int(claim_version)
            except (TypeError, ValueError):
                logger.critical(
                    "PUBLISH-CLAIM-VERSION-MISSING post=%s channel=%s; "
                    "refusing delivery without an attempt identity",
                    post_id, channel_db_id,
                )
                return False
        return True

    async def release_expired_pre_delivery_claims(
        self, channel_db_id: int, *, lease_seconds: int = 600,
    ) -> int:
        """Release only new-format claims whose Telegram send never started.

        Legacy claims have NULL publish_claimed_at and remain untouched.
        The channel row lock serializes recovery against claim acquisition
        and the delivery-start marker.
        """
        from database import DB_TYPE, TimeUtils
        from datetime import timedelta

        try:
            lease_seconds = max(60, min(int(lease_seconds), 3600))
        except (TypeError, ValueError):
            lease_seconds = 600
        cutoff = TimeUtils.utc_now() - timedelta(seconds=lease_seconds)
        stale_post_ids = []
        async with self.transaction() as conn:
            if DB_TYPE == "sqlite":
                await self._execute_with_conn(
                    conn, "UPDATE user_channels SET id = id WHERE id = ?",
                    channel_db_id,
                )
                channel_exists = await self._fetchval_with_conn(
                    conn, "SELECT 1 FROM user_channels WHERE id = ?",
                    channel_db_id,
                )
            else:
                channel_exists = await self._fetchval_with_conn(
                    conn, "SELECT id FROM user_channels WHERE id = ? FOR UPDATE",
                    channel_db_id,
                )
            if not channel_exists:
                return 0
            stale_rows = await self._fetchall_with_conn(
                conn,
                "SELECT id FROM posts WHERE channel_db_id = ? "
                "AND published = 2 AND publish_claimed_at IS NOT NULL "
                "AND publish_claimed_at <= ? "
                "AND COALESCE(publish_delivery_started, 0) = 0",
                channel_db_id, cutoff,
            )
            stale_post_ids = [
                int(row["id"]) for row in (stale_rows or [])
                if row.get("id") is not None
            ]
            if not stale_post_ids:
                return 0
            released = await self._execute_with_conn(
                conn,
                "UPDATE posts SET published = 0, publish_claimed_at = NULL, "
                "publish_delivery_started = 0 "
                "WHERE channel_db_id = ? AND published = 2 "
                "AND publish_claimed_at IS NOT NULL "
                "AND publish_claimed_at <= ? "
                "AND COALESCE(publish_delivery_started, 0) = 0",
                channel_db_id, cutoff,
            )
        if released > 0:
            for stale_post_id in stale_post_ids:
                try:
                    await self._invalidate_post_cache(stale_post_id)
                except Exception as cache_error:
                    logger.warning(
                        "PUBLISH-STALE-CLAIM-CACHE-INVALIDATE-FAILED "
                        "post=%s error=%s",
                        stale_post_id, cache_error, exc_info=True,
                    )
            logger.warning(
                "PUBLISH-STALE-PRE-SEND-CLAIMS-RELEASED channel=%s count=%s "
                "lease_seconds=%s",
                channel_db_id, released, lease_seconds,
            )
        return int(released or 0)

    async def mark_publish_delivery_started(
        self, post_id: int, channel_db_id: int, *,
        claim_version: int,
    ) -> bool:
        """Durably mark the Telegram send boundary before making the API call."""
        from database import DB_TYPE

        async with self.transaction() as conn:
            if DB_TYPE == "sqlite":
                await self._execute_with_conn(
                    conn, "UPDATE user_channels SET id = id WHERE id = ?",
                    channel_db_id,
                )
                channel_exists = await self._fetchval_with_conn(
                    conn, "SELECT 1 FROM user_channels WHERE id = ?",
                    channel_db_id,
                )
            else:
                channel_exists = await self._fetchval_with_conn(
                    conn, "SELECT id FROM user_channels WHERE id = ? FOR UPDATE",
                    channel_db_id,
                )
            if not channel_exists:
                return False
            updated = await self._execute_with_conn(
                conn,
                "UPDATE posts SET publish_delivery_started = 1 "
                "WHERE id = ? AND channel_db_id = ? AND published = 2 "
                "AND publish_claim_version = ?",
                post_id, channel_db_id, claim_version,
            )
        if updated <= 0:
            logger.error(
                "PUBLISH-DELIVERY-START-REJECTED post=%s channel=%s "
                "version=%s; Telegram call blocked",
                post_id, channel_db_id, claim_version,
            )
            return False
        logger.info(
            "PUBLISH-DELIVERY-STARTED post=%s channel=%s version=%s",
            post_id, channel_db_id, claim_version,
        )
        return True

    async def record_publish_telegram_receipt(
        self, post_id: int, channel_db_id: int, telegram_chat_id: int,
        telegram_message_id: int, *, claim_version: int,
    ) -> bool:
        """Persist Telegram's successful send response before sending more chunks."""
        from database import DB_TYPE, TimeUtils

        try:
            message_id = int(telegram_message_id)
            chat_id = int(telegram_chat_id)
        except (TypeError, ValueError):
            return False
        if message_id <= 0:
            return False

        async with self.transaction() as conn:
            if DB_TYPE == "sqlite":
                await self._execute_with_conn(
                    conn, "UPDATE user_channels SET id = id WHERE id = ?",
                    channel_db_id,
                )
                channel_exists = await self._fetchval_with_conn(
                    conn, "SELECT 1 FROM user_channels WHERE id = ?",
                    channel_db_id,
                )
            else:
                channel_exists = await self._fetchval_with_conn(
                    conn, "SELECT id FROM user_channels WHERE id = ? FOR UPDATE",
                    channel_db_id,
                )
            if not channel_exists:
                return False

            row = await self._fetchone_with_conn(
                conn,
                "SELECT p.publish_telegram_message_ids, "
                "p.publish_telegram_chat_id, uc.channel_id "
                "FROM posts p JOIN user_channels uc "
                "ON uc.id = p.channel_db_id "
                "WHERE p.id = ? AND p.channel_db_id = ? "
                "AND p.published = 2 AND p.publish_claim_version = ?",
                post_id, channel_db_id, claim_version,
            )
            if not row or int(row.get("channel_id") or 0) != chat_id:
                logger.error(
                    "PUBLISH-RECEIPT-CLAIM-MISMATCH post=%s channel=%s version=%s",
                    post_id, channel_db_id, claim_version,
                )
                return False
            existing_chat = row.get("publish_telegram_chat_id")
            if existing_chat is not None and int(existing_chat) != chat_id:
                logger.critical(
                    "PUBLISH-RECEIPT-CHAT-MISMATCH post=%s expected=%s got=%s",
                    post_id, existing_chat, chat_id,
                )
                return False
            try:
                ids = json.loads(row.get("publish_telegram_message_ids") or "[]")
                if not isinstance(ids, list):
                    ids = []
            except (TypeError, ValueError):
                ids = []
            if message_id not in ids:
                ids.append(message_id)
            await self._execute_with_conn(
                conn,
                "UPDATE posts SET publish_telegram_chat_id = ?, "
                "publish_telegram_message_ids = ?, "
                "publish_telegram_receipt_at = ? "
                "WHERE id = ? AND channel_db_id = ? AND published = 2 "
                "AND publish_claim_version = ?",
                chat_id, json.dumps(ids, separators=(",", ":")),
                TimeUtils.utc_now(), post_id, channel_db_id, claim_version,
            )
        logger.info(
            "PUBLISH-TELEGRAM-RECEIPT-SAVED post=%s channel=%s "
            "message_id=%s version=%s",
            post_id, channel_db_id, message_id, claim_version,
        )
        return True

    async def mark_publish_telegram_delivery_complete(
        self, post_id: int, channel_db_id: int, telegram_chat_id: int, *,
        claim_version: int,
    ) -> bool:
        """Mark all chunks delivered only after the complete send routine returns."""
        from database import DB_TYPE

        async with self.transaction() as conn:
            if DB_TYPE == "sqlite":
                await self._execute_with_conn(
                    conn, "UPDATE user_channels SET id = id WHERE id = ?",
                    channel_db_id,
                )
                channel_exists = await self._fetchval_with_conn(
                    conn, "SELECT 1 FROM user_channels WHERE id = ?",
                    channel_db_id,
                )
            else:
                channel_exists = await self._fetchval_with_conn(
                    conn, "SELECT id FROM user_channels WHERE id = ? FOR UPDATE",
                    channel_db_id,
                )
            if not channel_exists:
                return False
            valid_receipt = await self._fetchval_with_conn(
                conn,
                "SELECT 1 FROM posts p JOIN user_channels uc "
                "ON uc.id = p.channel_db_id "
                "WHERE p.id = ? AND p.channel_db_id = ? "
                "AND p.published = 2 AND p.publish_claim_version = ? "
                "AND p.publish_telegram_chat_id = uc.channel_id "
                "AND p.publish_telegram_chat_id = ? "
                "AND p.publish_telegram_message_ids IS NOT NULL "
                "AND p.publish_telegram_message_ids <> '[]'",
                post_id, channel_db_id, claim_version, telegram_chat_id,
            )
            if not valid_receipt:
                logger.error(
                    "PUBLISH-DELIVERY-COMPLETE-REJECTED post=%s channel=%s "
                    "version=%s",
                    post_id, channel_db_id, claim_version,
                )
                return False
            affected = await self._execute_with_conn(
                conn,
                "UPDATE posts SET publish_telegram_delivery_complete = 1 "
                "WHERE id = ? AND channel_db_id = ? AND published = 2 "
                "AND publish_claim_version = ? "
                "AND publish_telegram_chat_id = ? "
                "AND COALESCE(publish_telegram_delivery_complete, 0) <> 1",
                post_id, channel_db_id, claim_version, telegram_chat_id,
            )
            if affected > 0:
                logger.info(
                    "PUBLISH-TELEGRAM-DELIVERY-COMPLETE post=%s channel=%s "
                    "version=%s",
                    post_id, channel_db_id, claim_version,
                )
                return True

            # MySQL may report rowcount=0 when a retry sees the already-saved
            # value. Verify the exact claim instead of treating it as failure.
            already_complete = await self._fetchval_with_conn(
                conn,
                "SELECT 1 FROM posts WHERE id = ? AND channel_db_id = ? "
                "AND published = 2 AND publish_claim_version = ? "
                "AND publish_telegram_chat_id = ? "
                "AND publish_telegram_delivery_complete = 1",
                post_id, channel_db_id, claim_version, telegram_chat_id,
            )
            if already_complete:
                logger.info(
                    "PUBLISH-TELEGRAM-DELIVERY-COMPLETE-ALREADY-SAVED "
                    "post=%s channel=%s version=%s",
                    post_id, channel_db_id, claim_version,
                )
                return True
        return False

    async def reconcile_delivered_publish_claims(
        self, channel_db_id: int,
    ) -> int:
        """Complete only claims backed by a persisted Telegram API receipt."""
        from database import DB_TYPE

        async with self.transaction() as conn:
            if DB_TYPE == "sqlite":
                await self._execute_with_conn(
                    conn, "UPDATE user_channels SET id = id WHERE id = ?",
                    channel_db_id,
                )
                channel_exists = await self._fetchval_with_conn(
                    conn, "SELECT 1 FROM user_channels WHERE id = ?",
                    channel_db_id,
                )
            else:
                channel_exists = await self._fetchval_with_conn(
                    conn, "SELECT id FROM user_channels WHERE id = ? FOR UPDATE",
                    channel_db_id,
                )
            if not channel_exists:
                return 0
            rows = await self._fetchall_with_conn(
                conn,
                "SELECT p.id, p.publish_claim_version, "
                "p.publish_telegram_message_ids "
                "FROM posts p JOIN user_channels uc "
                "ON uc.id = p.channel_db_id "
                "WHERE p.channel_db_id = ? AND p.published = 2 "
                "AND p.publish_telegram_chat_id = uc.channel_id "
                "AND p.publish_telegram_message_ids IS NOT NULL "
                "AND p.publish_telegram_message_ids <> '[]' "
                "AND p.publish_telegram_delivery_complete = 1",
                channel_db_id,
            )

        completed = 0
        for row in rows or []:
            try:
                ids = json.loads(row.get("publish_telegram_message_ids") or "[]")
            except (TypeError, ValueError):
                continue
            if not isinstance(ids, list) or not ids:
                continue
            ok = await self.mark_published_and_advance(
                channel_db_id, int(row["id"]),
                claim_version=int(row["publish_claim_version"]),
                raise_on_error=True,
            )
            if ok:
                completed += 1
                logger.warning(
                    "PUBLISH-CLAIM-AUTO-RECONCILED post=%s channel=%s "
                    "telegram_message_ids=%s",
                    row["id"], channel_db_id, ids,
                )
        return completed

    async def release_post_publish_claim(
        self, post_id: int, channel_db_id: int, *,
        claim_version: int | None = None,
    ) -> bool:
        """Release a claim only after a definitive pre-delivery rejection.

        Use the parent channel row as the same lifecycle mutex as claim
        acquisition, completion, recycle and deletion. Without this lock a
        new claim can race a release on databases with row-level concurrency.
        """
        from database import DB_TYPE

        async with self.transaction() as conn:
            if DB_TYPE == "sqlite":
                # SQLite transactions are deferred; reserve the writer before
                # inspecting/updating the claim.
                await self._execute_with_conn(
                    conn,
                    "UPDATE user_channels SET id = id WHERE id = ?",
                    channel_db_id,
                )
                channel_exists = await self._fetchval_with_conn(
                    conn,
                    "SELECT 1 FROM user_channels WHERE id = ?",
                    channel_db_id,
                )
            else:
                channel_exists = await self._fetchval_with_conn(
                    conn,
                    "SELECT id FROM user_channels WHERE id = ? FOR UPDATE",
                    channel_db_id,
                )
            if not channel_exists:
                logger.error(
                    "PUBLISH-CLAIM-RELEASE-CHANNEL-MISSING "
                    "post=%s channel=%s",
                    post_id, channel_db_id,
                )
                return False

            claim_sql = (
                "SELECT 1 FROM posts WHERE id = ? AND channel_db_id = ? "
                "AND published = 2"
            )
            claim_params = [post_id, channel_db_id]
            if claim_version is not None:
                claim_sql += " AND publish_claim_version = ?"
                claim_params.append(claim_version)
            claim_exists = await self._fetchval_with_conn(
                conn, claim_sql, *claim_params,
            )
            if not claim_exists:
                logger.warning(
                    "PUBLISH-CLAIM-RELEASE-NOT-APPLIED post=%s channel=%s",
                    post_id, channel_db_id,
                )
                return False

            release_sql = (
                "UPDATE posts SET published = 0, publish_claimed_at = NULL, "
                "publish_delivery_started = 0 "
                "WHERE id = ? AND channel_db_id = ? AND published = 2"
            )
            release_params = [post_id, channel_db_id]
            if claim_version is not None:
                release_sql += " AND publish_claim_version = ?"
                release_params.append(claim_version)
            affected = await self._execute_with_conn(
                conn, release_sql, *release_params,
            )
            if affected <= 0:
                return False

        if affected > 0:
            try:
                await self._invalidate_post_cache(post_id)
            except Exception as cache_error:
                logger.warning(
                    "PUBLISH-CLAIM-RELEASE-CACHE-INVALIDATE-FAILED "
                    "post=%s error=%s",
                    post_id, cache_error, exc_info=True,
                )
            logger.info(
                "PUBLISH-CLAIM-RELEASED post=%s channel=%s",
                post_id, channel_db_id,
            )
            return True
        logger.warning(
            "PUBLISH-CLAIM-RELEASE-NOT-APPLIED post=%s channel=%s",
            post_id, channel_db_id,
        )
        return False

    async def ban_channel_after_publish_forbidden(
        self, channel_db_id: int, post_id: int, *,
        release_claim: bool,
        claim_version: int | None = None,
    ) -> bool:
        """Atomically stop new claims and optionally release a definitive rejection.

        The parent channel row is the same mutex used by claim acquisition.
        A claim is released only in the transaction that confirms the channel
        is banned, so another publisher cannot slip into a release/ban gap.
        """
        from database import DB_TYPE

        async with self.transaction() as conn:
            if DB_TYPE == "sqlite":
                await self._execute_with_conn(
                    conn,
                    "UPDATE user_channels SET id = id WHERE id = ?",
                    channel_db_id,
                )
                channel_exists = await self._fetchval_with_conn(
                    conn,
                    "SELECT id FROM user_channels WHERE id = ?",
                    channel_db_id,
                )
            else:
                channel_exists = await self._fetchval_with_conn(
                    conn,
                    "SELECT id FROM user_channels WHERE id = ? FOR UPDATE",
                    channel_db_id,
                )
            if not channel_exists:
                return False

            claim_sql = (
                "SELECT 1 FROM posts WHERE id = ? AND channel_db_id = ? "
                "AND published = 2"
            )
            claim_params = [post_id, channel_db_id]
            if claim_version is not None:
                claim_sql += " AND publish_claim_version = ?"
                claim_params.append(claim_version)
            claim_exists = await self._fetchval_with_conn(
                conn, claim_sql, *claim_params,
            )
            if not claim_exists:
                logger.error(
                    "PUBLISH-FORBIDDEN-CLAIM-MISSING post=%s channel=%s",
                    post_id, channel_db_id,
                )
                return False

            await self._execute_with_conn(
                conn,
                "UPDATE user_channels SET banned = 1 WHERE id = ?",
                channel_db_id,
            )
            banned = await self._fetchval_with_conn(
                conn,
                "SELECT banned FROM user_channels WHERE id = ?",
                channel_db_id,
            )
            if int(banned or 0) != 1:
                logger.error(
                    "PUBLISH-FORBIDDEN-BAN-UNCONFIRMED channel=%s",
                    channel_db_id,
                )
                return False

            if release_claim:
                release_sql = (
                    "UPDATE posts SET published = 0, publish_claimed_at = NULL, "
                    "publish_delivery_started = 0 "
                    "WHERE id = ? AND channel_db_id = ? AND published = 2"
                )
                release_params = [post_id, channel_db_id]
                if claim_version is not None:
                    release_sql += " AND publish_claim_version = ?"
                    release_params.append(claim_version)
                released = await self._execute_with_conn(
                    conn, release_sql, *release_params,
                )
                if released <= 0:
                    logger.error(
                        "PUBLISH-FORBIDDEN-RELEASE-UNCONFIRMED "
                        "post=%s channel=%s",
                        post_id, channel_db_id,
                    )
                    return False

        try:
            await self._invalidate_post_cache(post_id)
        except Exception as cache_error:
            logger.warning(
                "PUBLISH-FORBIDDEN-CACHE-INVALIDATE-FAILED "
                "post=%s error=%s",
                post_id, cache_error, exc_info=True,
            )
        logger.warning(
            "PUBLISH-FORBIDDEN-CHANNEL-BANNED channel=%s post=%s "
            "claim_released=%s",
            channel_db_id, post_id, release_claim,
        )
        return True

    async def mark_post_published(
        self, post_id: int, channel_db_id: int,
    ) -> bool:
        """Complete only the post currently claimed for this channel."""
        from database import TimeUtils

        affected = await self.execute(
            "UPDATE posts SET published = 1, published_at = ?, "
            "fail_count = 0, publish_claimed_at = NULL, "
            "publish_delivery_started = 0 WHERE id = ? AND channel_db_id = ? "
            "AND published = 2",
            (TimeUtils.utc_now(), post_id, channel_db_id),
        )
        if affected <= 0:
            logger.error(
                "PUBLISH-COMPLETE-REJECTED post=%s channel=%s; "
                "claim ownership/state not confirmed",
                post_id, channel_db_id,
            )
            return False
        await self._invalidate_post_cache(post_id)
        logger.info(
            "PUBLISH-COMPLETE-SUCCEEDED post=%s channel=%s",
            post_id, channel_db_id,
        )
        return True

    async def increment_post_fail(self, post_id: int) -> bool:
        """
        زيادة عدّاد فشل المنشور.
        ✅ v7.5.26 FIX-A: إبطال كاش القناة بعد الزيادة.
        """
        result = await self.execute(
            "UPDATE posts SET fail_count = fail_count + 1 "
            "WHERE id = ? AND published = 0",
            (post_id,),
        ) > 0

        if result:
            await self._invalidate_post_cache(post_id)

        return result

    async def delete_post(
        self, user_id: int, post_id: int, channel_db_id: int
    ) -> bool:
        """
        حذف منشور.
        ✅ v7.5.27 GAP-3: فحص removed_at IS NULL.
        """
        from database import internal_cache, CACHE_AVAILABLE
        from database import invalidate_user_cache, posts_cache
        from database import channels_cache

        if await self._has_removed_at_column():
            exists = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id = ? AND user_id = ? "
                "AND removed_at IS NULL",
                (channel_db_id, user_id),
            )
        else:
            exists = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id = ? AND user_id = ?",
                (channel_db_id, user_id),
            )
        if not exists:
            return False

        result = await self.execute(
            "DELETE FROM posts "
            "WHERE id = ? AND channel_db_id = ? AND COALESCE(published, 0) <> 2",
            (post_id, channel_db_id),
        ) > 0

        if result:
            await internal_cache.invalidate(f"user_{user_id}")
            await internal_cache.invalidate(
                f"channel_info_{channel_db_id}"
            )
            await internal_cache.invalidate(
                f"start_data_{user_id}"
            )
            if CACHE_AVAILABLE:
                await invalidate_user_cache(user_id)
                await posts_cache.invalidate(channel_db_id)
                await channels_cache.invalidate(user_id)
        return result

    async def reset_posts(
        self, user_id: int, channel_db_id: int
    ) -> int:
        """
        إعادة تعيين كل منشورات القناة (published=0).
        ✅ v7.5.27 GAP-2: فحص removed_at IS NULL.
        """
        from database import internal_cache, CACHE_AVAILABLE
        from database import invalidate_user_cache, posts_cache
        from database import channels_cache

        try:
            async with self.transaction() as conn:
                if await self._has_removed_at_column():
                    owns = await self._fetchval_with_conn(
                        conn,
                        "SELECT 1 FROM user_channels "
                        "WHERE id = ? AND user_id = ? AND banned = 0 "
                        "AND removed_at IS NULL",
                        channel_db_id, user_id,
                    )
                else:
                    owns = await self._fetchval_with_conn(
                        conn,
                        "SELECT 1 FROM user_channels "
                        "WHERE id = ? AND user_id = ? AND banned = 0",
                        channel_db_id, user_id,
                    )
                if not owns:
                    logger.warning(
                        f"⚠️ reset_posts: المستخدم {user_id} "
                        f"لا يملك القناة {channel_db_id} "
                        f"(أو مُزالة/محظورة)"
                    )
                    return 0

                await self._execute_with_conn(
                    conn,
                    "UPDATE posts SET published = 0, fail_count = 0 "
                    "WHERE channel_db_id = ? "
                    "AND COALESCE(published, 0) IN (0, 1)",
                    channel_db_id,
                )

                count = await self._fetchval_with_conn(
                    conn,
                    "SELECT COUNT(*) FROM posts "
                    "WHERE channel_db_id = ? AND published = 0",
                    channel_db_id,
                    default=0,
                )

                await internal_cache.invalidate(f"user_{user_id}")
                await internal_cache.invalidate(
                    f"channel_info_{channel_db_id}"
                )
                await internal_cache.invalidate(
                    f"start_data_{user_id}"
                )
                if CACHE_AVAILABLE:
                    await invalidate_user_cache(user_id)
                    await posts_cache.invalidate(channel_db_id)
                    await channels_cache.invalidate(user_id)

                logger.info(
                    f"♻️ إعادة تدوير: {count} منشور "
                    f"للقناة {channel_db_id}"
                )
                return count

        except Exception as e:
            logger.error(
                f"❌ Error in reset_posts: {e}", exc_info=True
            )
            return 0

    async def get_user_posts(
        self, user_id: int, channel_db_id: int, limit: int = 10
    ) -> List[Dict]:
        """
        جلب آخر منشورات القناة.
        ✅ v7.5.27 GAP-4: فحص removed_at IS NULL.
        """
        from database import CACHE_AVAILABLE, posts_cache

        if await self._has_removed_at_column():
            exists = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id = ? AND user_id = ? "
                "AND removed_at IS NULL",
                (channel_db_id, user_id),
            )
        else:
            exists = await self.fetchval(
                "SELECT 1 FROM user_channels "
                "WHERE id = ? AND user_id = ?",
                (channel_db_id, user_id),
            )
        if not exists:
            return []

        if CACHE_AVAILABLE:
            cached = await posts_cache.get_posts(
                channel_db_id, limit
            )
            if cached is not None:
                return cached

        posts = await self.fetchall(
            """SELECT id, text, media_type, published,
                      fail_count, created_at
               FROM posts WHERE channel_db_id = ?
               ORDER BY created_at DESC LIMIT ?""",
            (channel_db_id, limit),
        )
        if CACHE_AVAILABLE:
            await posts_cache.set_posts(channel_db_id, posts, limit)
        return posts


__all__ = ["ChannelsPostsMixin"]


# ═════════════════════════════════════════════════════════════════════
# LOAD BEACON — v7.5.31
# ═════════════════════════════════════════════════════════════════════

try:
    logger.info(
        "✅ database_channels_posts.py v7.5.31 loaded | "
        "FIX-PD-2: publish-trigger-after-commit ✅ | "
        "FIX-TEXT-HASH-GUARD: safe-ensure-text-hash ✅ | "
        "FIX-TRIGGER-ASYNC: sync+async-trigger ✅ | "
        "FIX-CLEANUP-1: total>0-dedup ✅ | "
        "✅ v7.5.30 FIX-PD-1 preserved | "
        "✅ v7.5.29 FIX-J1 preserved | "
        "✅ v7.5.28..v7.5.23 all preserved | "
        "Methods: 31 (channels + posts)"
    )
except Exception:
    pass