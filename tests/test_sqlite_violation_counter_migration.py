import unittest

import aiosqlite

import database as database_module


class SQLiteViolationCounterMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_table_gets_all_counter_columns_without_losing_data(self):
        if database_module.USE_POSTGRES or database_module.USE_MYSQL:
            self.skipTest("requires SQLite database adapter")

        db = database_module.Database()
        async with aiosqlite.connect(":memory:") as conn:
            await conn.execute(
                """
                CREATE TABLE user_violations (
                    user_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    violation_count INTEGER DEFAULT 0,
                    last_violation_time TEXT,
                    PRIMARY KEY (user_id, chat_id)
                )
                """
            )
            await conn.execute(
                """
                INSERT INTO user_violations
                    (user_id, chat_id, violation_count, last_violation_time)
                VALUES (?, ?, ?, ?)
                """,
                (71001, -10071001, 2, "2026-12-20 12:30:00"),
            )
            await conn.commit()

            migration = [
                ("counter_version", "BIGINT DEFAULT 0"),
                ("penalty_cycle_claimed", "BIGINT DEFAULT NULL"),
            ]
            added = await db._execute_batch_migrations(
                conn, "user_violations", migration
            )
            self.assertEqual(added, 2)

            cursor = await conn.execute(
                "PRAGMA table_info(user_violations)"
            )
            columns = {row[1] for row in await cursor.fetchall()}
            await cursor.close()
            self.assertIn("counter_version", columns)
            self.assertIn("penalty_cycle_claimed", columns)

            cursor = await conn.execute(
                """
                SELECT violation_count, last_violation_time, counter_version,
                       penalty_cycle_claimed
                FROM user_violations
                WHERE user_id = ? AND chat_id = ?
                """,
                (71001, -10071001),
            )
            row = await cursor.fetchone()
            await cursor.close()
            self.assertEqual(row, (2, "2026-12-20 12:30:00", 0, None))

            # A repeated migration must be a no-op and preserve the row.
            added_again = await db._execute_batch_migrations(
                conn, "user_violations", migration
            )
            self.assertEqual(added_again, 0)

            cursor = await conn.execute(
                "SELECT COUNT(*) FROM pragma_table_info('user_violations') "
                "WHERE name IN ('counter_version', 'penalty_cycle_claimed')"
            )
            self.assertEqual((await cursor.fetchone())[0], 2)
            await cursor.close()


if __name__ == "__main__":
    unittest.main()
