"""Regression tests for the /posts_stats cross-database query parameters."""
import ast
import asyncio
import logging
import sqlite3
import time
import unittest
from pathlib import Path
from types import SimpleNamespace


def load_handler(db):
    source = Path("bot.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    function = next(
        node for node in module.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "cmd_posts_stats"
    )
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    sent = []

    class Message:
        async def reply_text(self, text, **kwargs):
            sent.append(text)

    namespace = {
        "DB": db,
        "_resolve_admin_guard": lambda context: {7},
        "logger": logging.getLogger(__name__),
        "time": time,
        "_BOT_METRICS": {"started_at": time.monotonic()},
    }
    exec(compile(isolated, "bot.py", "exec"), namespace)
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=7),
        effective_message=Message(),
    )
    asyncio.run(namespace["cmd_posts_stats"](update, SimpleNamespace()))
    return sent[0]


class PostsStatsQueryTest(unittest.TestCase):
    def test_postgres_and_mysql_bind_integer_and_keep_cutoff_in_sql(self):
        for db_type, cutoff in (
            ("postgres", "NOW() - INTERVAL '24 hours'"),
            ("postgresql", "NOW() - INTERVAL '24 hours'"),
            ("mysql", "NOW() - INTERVAL 24 HOUR"),
            ("mariadb", "NOW() - INTERVAL 24 HOUR"),
        ):
            with self.subTest(db_type=db_type):
                class FakeDB:
                    DB_TYPE = db_type

                    def __init__(self):
                        self.calls = []

                    async def fetchone(self, sql, params=None):
                        self.calls.append((sql, params))
                        return (3,)

                db = FakeDB()
                report = load_handler(db)
                stats_sql, stats_params = db.calls[1]
                self.assertIn(cutoff, stats_sql)
                self.assertIn("published = ?", stats_sql)
                self.assertEqual(stats_params, (1,))
                self.assertIn("published (24h): <b>3</b>", report)

    def test_sqlite_executes_real_recent_published_count(self):
        class SQLiteDB:
            DB_TYPE = "sqlite"

            def __init__(self):
                self.conn = sqlite3.connect(":memory:")
                self.conn.execute(
                    "CREATE TABLE posts (published INTEGER, created_at TEXT)"
                )
                self.conn.execute(
                    "INSERT INTO posts VALUES (1, datetime('now', '-1 hour'))"
                )
                self.conn.execute(
                    "INSERT INTO posts VALUES (1, datetime('now', '-30 hours'))"
                )
                self.conn.execute(
                    "INSERT INTO posts VALUES (0, datetime('now', '-1 hour'))"
                )

            async def fetchone(self, sql, params=None):
                return self.conn.execute(sql, params or ()).fetchone()

        report = load_handler(SQLiteDB())
        self.assertIn("published (24h): <b>1</b>", report)


if __name__ == "__main__":
    unittest.main()
