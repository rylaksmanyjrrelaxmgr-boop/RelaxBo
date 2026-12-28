"""Live MySQL coverage for the aggregate user-group count query.

Uses only the isolated MySQL CI service and connection-local temporary tables.
"""
import os
import unittest
from urllib.parse import unquote, urlparse


from database_groups import GroupsMixin


class _GroupCache:
    async def get(self, user_id):
        return None


class _MySQLGroupsHarness(GroupsMixin):
    USE_MYSQL = True
    USE_POSTGRES = False
    CACHE_AVAILABLE = False

    def __init__(self, connection):
        self.connection = connection
        self.groups_cache = _GroupCache()

    def _prepare_query(self, query):
        return query.replace("?", "%s")

    async def fetchval(self, query, params):
        try:
            async with self.connection.cursor() as cursor:
                await cursor.execute(query, params)
                row = await cursor.fetchone()
                return row[0] if row else None
        except Exception as exc:
            self.last_error = repr(exc)
            raise


@unittest.skipUnless(
    os.getenv("RELAXBO_TEST_MYSQL_URL"),
    "RELAXBO_TEST_MYSQL_URL is not configured",
)
class CountUserGroupsMySQLIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import asyncmy

        parsed = urlparse(os.environ["RELAXBO_TEST_MYSQL_URL"])
        self.connection = await asyncmy.connect(
            host=parsed.hostname or "127.0.0.1",
            port=parsed.port or 3306,
            user=unquote(parsed.username or ""),
            password=unquote(parsed.password or ""),
            db=(parsed.path or "/").lstrip("/"),
            charset="utf8mb4",
            autocommit=True,
        )
        # Temporary tables are isolated to this connection and disappear
        # automatically when the test closes it; no shared CI/production
        # tables are created or modified.
        async with self.connection.cursor() as cursor:
            await cursor.execute(
                """
                CREATE TEMPORARY TABLE bot_groups (
                    chat_id BIGINT PRIMARY KEY,
                    added_by BIGINT
                )
                """
            )
            for table, owner_column in (
                ("user_groups_link", "user_id"),
                ("hidden_owner_groups", "owner_id"),
                ("hidden_admins", "admin_id"),
                ("group_admins", "user_id"),
            ):
                await cursor.execute(
                    f"CREATE TEMPORARY TABLE {table} "
                    f"({owner_column} BIGINT, chat_id BIGINT)"
                )
            await cursor.execute(
                """
                CREATE TEMPORARY TABLE anonymous_admins (
                    user_id BIGINT,
                    anonymous_id BIGINT,
                    chat_id BIGINT
                )
                """
            )
        self.db = _MySQLGroupsHarness(self.connection)
        self.db.last_error = None

    async def asyncTearDown(self):
        if getattr(self, "connection", None) is not None:
            await self.connection.ensure_closed()

    async def test_aggregate_query_counts_all_membership_sources(self):
        user_id = 880002
        async with self.connection.cursor() as cursor:
            await cursor.executemany(
                "INSERT INTO bot_groups(chat_id, added_by) VALUES (%s, %s)",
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
            await cursor.executemany(
                "INSERT INTO user_groups_link(user_id, chat_id) VALUES (%s, %s)",
                [(user_id, 11), (user_id, 12)],
            )
            await cursor.execute(
                "INSERT INTO hidden_owner_groups(owner_id, chat_id) VALUES (%s, %s)",
                (user_id, 13),
            )
            await cursor.execute(
                "INSERT INTO hidden_admins(admin_id, chat_id) VALUES (%s, %s)",
                (user_id, 14),
            )
            await cursor.execute(
                "INSERT INTO group_admins(user_id, chat_id) VALUES (%s, %s)",
                (user_id, 15),
            )
            await cursor.execute(
                "INSERT INTO anonymous_admins(user_id, anonymous_id, chat_id) "
                "VALUES (%s, %s, %s)",
                (user_id, 999, 16),
            )
            await cursor.execute(
                "INSERT INTO anonymous_admins(user_id, anonymous_id, chat_id) "
                "VALUES (%s, %s, %s)",
                (999, user_id, 10),
            )

        # Seven distinct groups across all membership sources, including
        # overlapping memberships that must be counted only once.
        actual = await self.db.count_user_groups(user_id)
        self.assertEqual(actual, 7, f"MySQL query error: {self.db.last_error}")


if __name__ == "__main__":
    unittest.main()
