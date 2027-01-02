"""Live database integration for idempotent Telegram delivery completion.

Uses isolated CI PostgreSQL/MySQL services and connection-local temporary tables.
No shared application tables are created or modified.
"""
import os
import re
import unittest
from contextlib import asynccontextmanager
from urllib.parse import unquote, urlparse
from unittest.mock import patch

import database
from database_channels_posts import ChannelsPostsMixin


class _DeliveryCompletionHarness(ChannelsPostsMixin):
    def __init__(self, connection, db_type):
        self.connection = connection
        self.db_type = db_type

    @asynccontextmanager
    async def transaction(self):
        if self.db_type == "mysql":
            await self.connection.begin()
            try:
                yield self.connection
            except Exception:
                await self.connection.rollback()
                raise
            else:
                await self.connection.commit()
            return

        transaction = self.connection.transaction()
        await transaction.start()
        try:
            yield self.connection
        except Exception:
            await transaction.rollback()
            raise
        else:
            await transaction.commit()

    async def _fetchval_with_conn(self, conn, query, *params):
        if self.db_type == "mysql":
            async with conn.cursor() as cursor:
                await cursor.execute(query.replace("?", "%s"), params)
                row = await cursor.fetchone()
                return row[0] if row else None
        sql = re.sub(r"\\?", lambda _: f"${next(self._placeholder_counter)}", query)
        return await conn.fetchval(sql, *params)

    async def _execute_with_conn(self, conn, query, *params):
        if self.db_type == "mysql":
            async with conn.cursor() as cursor:
                await cursor.execute(query.replace("?", "%s"), params)
                return cursor.rowcount
        self._placeholder_counter = iter(range(1, len(params) + 1))
        sql = re.sub(r"\\?", lambda _: f"${next(self._placeholder_counter)}", query)
        result = await conn.execute(sql, *params)
        try:
            return int(result.rsplit(" ", 1)[-1])
        except (ValueError, TypeError):
            return 0

    async def _reset_placeholder_counter(self):
        self._placeholder_counter = iter(range(1, 100))


class PublishDeliveryCompleteDatabaseIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def _exercise(self, db_type, dsn):
        parsed = urlparse(dsn)
        if db_type == "mysql":
            import asyncmy

            connection = await asyncmy.connect(
                host=parsed.hostname or "127.0.0.1",
                port=parsed.port or 3306,
                user=unquote(parsed.username or ""),
                password=unquote(parsed.password or ""),
                db=(parsed.path or "/").lstrip("/"),
                charset="utf8mb4",
                autocommit=False,
            )
        else:
            import asyncpg

            connection = await asyncpg.connect(dsn)

        try:
            if db_type == "mysql":
                async with connection.cursor() as cursor:
                    await cursor.execute(
                        "CREATE TEMPORARY TABLE user_channels "
                        "(id BIGINT PRIMARY KEY, channel_id BIGINT NOT NULL)"
                    )
                    await cursor.execute(
                        "CREATE TEMPORARY TABLE posts ("
                        "id BIGINT PRIMARY KEY, channel_db_id BIGINT NOT NULL, "
                        "published INTEGER NOT NULL, publish_claim_version BIGINT NOT NULL, "
                        "publish_telegram_chat_id BIGINT NOT NULL, "
                        "publish_telegram_message_ids TEXT NOT NULL, "
                        "publish_telegram_delivery_complete INTEGER NOT NULL DEFAULT 0)"
                    )
                    await cursor.execute(
                        "INSERT INTO user_channels(id, channel_id) VALUES (22, -10022)"
                    )
                    await cursor.execute(
                        "INSERT INTO posts(id, channel_db_id, published, "
                        "publish_claim_version, publish_telegram_chat_id, "
                        "publish_telegram_message_ids) "
                        "VALUES (901, 22, 2, 7, -10022, '[10,11]'), "
                        "(902, 22, 2, 8, -10022, '[12]')"
                    )
            else:
                await connection.execute(
                    "CREATE TEMP TABLE user_channels "
                    "(id BIGINT PRIMARY KEY, channel_id BIGINT NOT NULL)"
                )
                await connection.execute(
                    "CREATE TEMP TABLE posts ("
                    "id BIGINT PRIMARY KEY, channel_db_id BIGINT NOT NULL, "
                    "published INTEGER NOT NULL, publish_claim_version BIGINT NOT NULL, "
                    "publish_telegram_chat_id BIGINT NOT NULL, "
                    "publish_telegram_message_ids TEXT NOT NULL, "
                    "publish_telegram_delivery_complete INTEGER NOT NULL DEFAULT 0)"
                )
                await connection.execute(
                    "INSERT INTO user_channels(id, channel_id) VALUES (22, -10022)"
                )
                await connection.execute(
                    "INSERT INTO posts(id, channel_db_id, published, "
                    "publish_claim_version, publish_telegram_chat_id, "
                    "publish_telegram_message_ids) "
                    "VALUES (901, 22, 2, 7, -10022, '[10,11]'), "
                    "(902, 22, 2, 8, -10022, '[12]')"
                )

            harness = _DeliveryCompletionHarness(connection, db_type)
            with patch.object(database, "DB_TYPE", db_type):
                first = await harness.mark_publish_telegram_delivery_complete(
                    901, 22, -10022, claim_version=7
                )
                retry = await harness.mark_publish_telegram_delivery_complete(
                    901, 22, -10022, claim_version=7
                )
                stale_claim = await harness.mark_publish_telegram_delivery_complete(
                    902, 22, -10022, claim_version=7
                )

            self.assertIs(first, True, f"{db_type}: first completion should update the row")
            self.assertIs(retry, True, f"{db_type}: retry should verify the saved completion")
            self.assertIs(stale_claim, False, f"{db_type}: mismatched claim must be rejected")
        finally:
            if db_type == "mysql":
                await connection.ensure_closed()
            else:
                await connection.close()

    @unittest.skipUnless(
        os.getenv("RELAXBO_TEST_MYSQL_URL"),
        "requires isolated MySQL CI service",
    )
    async def test_mysql_delivery_completion_retry_is_idempotent(self):
        await self._exercise("mysql", os.environ["RELAXBO_TEST_MYSQL_URL"])

    @unittest.skipUnless(
        os.getenv("RELAXBO_TEST_DATABASE_URL"),
        "requires isolated PostgreSQL CI service",
    )
    async def test_postgres_delivery_completion_retry_is_idempotent(self):
        await self._exercise("postgres", os.environ["RELAXBO_TEST_DATABASE_URL"])


if __name__ == "__main__":
    unittest.main()
