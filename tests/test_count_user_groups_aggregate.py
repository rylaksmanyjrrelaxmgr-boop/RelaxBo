"""Regression tests for the aggregate group-count query."""

import sqlite3
import unittest

from database_groups import GroupsMixin


class _GroupCache:
    def __init__(self, value=None):
        self.value = value

    async def get(self, user_id):
        return self.value


class _SQLiteGroupsHarness(GroupsMixin):
    def __init__(self, cached_groups=None):
        self.CACHE_AVAILABLE = True
        self.groups_cache = _GroupCache(cached_groups)
        self.connection = sqlite3.connect(":memory:")
        self.connection.executescript(
            """
            CREATE TABLE bot_groups (chat_id INTEGER PRIMARY KEY, added_by INTEGER);
            CREATE TABLE user_groups_link (user_id INTEGER, chat_id INTEGER);
            CREATE TABLE hidden_owner_groups (owner_id INTEGER, chat_id INTEGER);
            CREATE TABLE hidden_admins (admin_id INTEGER, chat_id INTEGER);
            CREATE TABLE group_admins (user_id INTEGER, chat_id INTEGER);
            CREATE TABLE anonymous_admins (
                user_id INTEGER, anonymous_id INTEGER, chat_id INTEGER
            );
            """
        )
        self.fetchval_calls = []

    def _prepare_query(self, query):
        return query

    async def fetchval(self, query, params):
        self.fetchval_calls.append((query, params))
        row = self.connection.execute(query, params).fetchone()
        return row[0] if row else None

    async def get_user_groups(self, *args, **kwargs):
        raise AssertionError("count_user_groups must not load full group rows")

    def close(self):
        self.connection.close()


class CountUserGroupsAggregateTests(unittest.IsolatedAsyncioTestCase):
    async def test_counts_all_membership_sources_and_deduplicates(self):
        db = _SQLiteGroupsHarness()
        self.addCleanup(db.close)
        user_id = 500

        db.connection.executemany(
            "INSERT INTO bot_groups(chat_id, added_by) VALUES (?, ?)",
            [
                (10, user_id),
                (11, user_id),
                (12, 900),
                (13, 900),
                (14, 900),
                (15, 900),
                (16, 900),
            ],
        )
        db.connection.executemany(
            "INSERT INTO user_groups_link(user_id, chat_id) VALUES (?, ?)",
            [(user_id, 11), (user_id, 12)],
        )
        db.connection.execute(
            "INSERT INTO hidden_owner_groups(owner_id, chat_id) VALUES (?, ?)",
            (user_id, 13),
        )
        db.connection.execute(
            "INSERT INTO hidden_admins(admin_id, chat_id) VALUES (?, ?)",
            (user_id, 14),
        )
        db.connection.execute(
            "INSERT INTO group_admins(user_id, chat_id) VALUES (?, ?)",
            (user_id, 15),
        )
        db.connection.execute(
            "INSERT INTO anonymous_admins(user_id, anonymous_id, chat_id) "
            "VALUES (?, ?, ?)",
            (user_id, 999, 16),
        )
        db.connection.execute(
            "INSERT INTO anonymous_admins(user_id, anonymous_id, chat_id) "
            "VALUES (?, ?, ?)",
            (999, user_id, 10),
        )
        db.connection.commit()

        result = await db.count_user_groups(user_id)

        self.assertEqual(result, 7)
        self.assertEqual(len(db.fetchval_calls), 1)
        self.assertNotIn("SELECT bg.chat_id, bg.chat_name", db.fetchval_calls[0][0])

    async def test_cached_group_list_is_used_without_query(self):
        db = _SQLiteGroupsHarness(cached_groups=[{"chat_id": 1}, {"chat_id": 2}])
        self.addCleanup(db.close)

        result = await db.count_user_groups(501)

        self.assertEqual(result, 2)
        self.assertEqual(db.fetchval_calls, [])

    async def test_force_refresh_bypasses_group_list_cache(self):
        db = _SQLiteGroupsHarness(cached_groups=[{"chat_id": 1}, {"chat_id": 2}])
        self.addCleanup(db.close)
        db.connection.execute(
            "INSERT INTO bot_groups(chat_id, added_by) VALUES (?, ?)",
            (30, 501),
        )
        db.connection.commit()

        result = await db.count_user_groups(501, force_refresh=True)

        self.assertEqual(result, 1)
        self.assertEqual(len(db.fetchval_calls), 1)

    async def test_preserves_existing_100_group_display_limit(self):
        db = _SQLiteGroupsHarness()
        self.addCleanup(db.close)
        db.connection.executemany(
            "INSERT INTO bot_groups(chat_id, added_by) VALUES (?, ?)",
            [(chat_id, 502) for chat_id in range(1, 106)],
        )
        db.connection.commit()

        result = await db.count_user_groups(502)

        self.assertEqual(result, 100)

    async def test_invalid_user_id_returns_zero_without_query(self):
        db = _SQLiteGroupsHarness()
        self.addCleanup(db.close)

        self.assertEqual(await db.count_user_groups(0), 0)
        self.assertEqual(db.fetchval_calls, [])


if __name__ == "__main__":
    unittest.main()
