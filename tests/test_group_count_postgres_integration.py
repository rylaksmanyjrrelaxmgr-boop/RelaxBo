"""Live PostgreSQL coverage for the aggregate user-group count query."""

import os
import unittest

import asyncpg

from database_groups import GroupsMixin


class _GroupCache:
    async def get(self, user_id):
        return None


class _PostgresGroupsHarness(GroupsMixin):
    USE_POSTGRES = True
    CACHE_AVAILABLE = False

    def __init__(self, connection):
        self.connection = connection
        self.groups_cache = _GroupCache()

    async def fetchval(self, query, params):
        return await self.connection.fetchval(query, *params)


@unittest.skipUnless(
    os.getenv("RELAXBO_TEST_DATABASE_URL"),
    "RELAXBO_TEST_DATABASE_URL is not configured",
)
class CountUserGroupsPostgresIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.connection = await asyncpg.connect(
            os.environ["RELAXBO_TEST_DATABASE_URL"]
        )
        await self.connection.execute(
            """
            CREATE TEMP TABLE bot_groups (
                chat_id BIGINT PRIMARY KEY,
                added_by BIGINT
            );
            CREATE TEMP TABLE user_groups_link (
                user_id BIGINT,
                chat_id BIGINT
            );
            CREATE TEMP TABLE hidden_owner_groups (
                owner_id BIGINT,
                chat_id BIGINT
            );
            CREATE TEMP TABLE hidden_admins (
                admin_id BIGINT,
                chat_id BIGINT
            );
            CREATE TEMP TABLE group_admins (
                user_id BIGINT,
                chat_id BIGINT
            );
            CREATE TEMP TABLE anonymous_admins (
                user_id BIGINT,
                anonymous_id BIGINT,
                chat_id BIGINT
            );
            """
        )
        self.db = _PostgresGroupsHarness(self.connection)

    async def asyncTearDown(self):
        await self.connection.close()

    async def test_aggregate_query_counts_all_membership_sources(self):
        user_id = 880001
        await self.connection.executemany(
            "INSERT INTO bot_groups(chat_id, added_by) VALUES($1, $2)",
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
        await self.connection.executemany(
            "INSERT INTO user_groups_link(user_id, chat_id) VALUES($1, $2)",
            [(user_id, 11), (user_id, 12)],
        )
        await self.connection.execute(
            "INSERT INTO hidden_owner_groups(owner_id, chat_id) VALUES($1, $2)",
            user_id, 13,
        )
        await self.connection.execute(
            "INSERT INTO hidden_admins(admin_id, chat_id) VALUES($1, $2)",
            user_id, 14,
        )
        await self.connection.execute(
            "INSERT INTO group_admins(user_id, chat_id) VALUES($1, $2)",
            user_id, 15,
        )
        await self.connection.execute(
            "INSERT INTO anonymous_admins(user_id, anonymous_id, chat_id) "
            "VALUES($1, $2, $3)",
            user_id, 999, 16,
        )
        await self.connection.execute(
            "INSERT INTO anonymous_admins(user_id, anonymous_id, chat_id) "
            "VALUES($1, $2, $3)",
            999, user_id, 10,
        )

        self.assertEqual(await self.db.count_user_groups(user_id), 7)


if __name__ == "__main__":
    unittest.main()
