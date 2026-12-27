import unittest

from post_metrics import read_posts_count_from_db


class _FakeDB:
    def __init__(self, db_type, responses):
        self.DB_TYPE = db_type
        self.responses = list(responses)
        self.queries = []

    async def fetchone(self, query):
        self.queries.append(query)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class PublishedPostMetricsTests(unittest.IsolatedAsyncioTestCase):
    async def test_publication_timestamp_is_authoritative(self):
        db = _FakeDB("postgres", [{"n": 3}])
        self.assertEqual(await read_posts_count_from_db(db), 3)
        self.assertIn("published_at", db.queries[0])
        self.assertNotIn("created_at", db.queries[0])

    async def test_missing_published_at_prefers_created_at_before_sent_at(self):
        db = _FakeDB("postgres", [
            RuntimeError("column published_at does not exist"),
            {"n": 8},
            {"n": 5},
        ])
        self.assertEqual(await read_posts_count_from_db(db), 8)
        self.assertEqual(len(db.queries), 2)
        self.assertIn("created_at", db.queries[1])
        self.assertNotIn("sent_at", db.queries[1])

    async def test_sent_at_is_last_postgres_compatibility_fallback(self):
        db = _FakeDB("postgres", [
            RuntimeError("column published_at does not exist"),
            RuntimeError("column created_at does not exist"),
            {"n": 8},
        ])
        self.assertEqual(await read_posts_count_from_db(db), 8)
        self.assertIn("sent_at", db.queries[2])

    async def test_mysql_and_sqlite_missing_publication_column_use_created_at(self):
        mysql = _FakeDB("mysql", [
            RuntimeError("Unknown column 'published_at'"),
            {"n": 7},
        ])
        sqlite = _FakeDB("sqlite", [
            RuntimeError("no such column: published_at"),
            {"n": 9},
        ])

        self.assertEqual(await read_posts_count_from_db(mysql), 7)
        self.assertEqual(await read_posts_count_from_db(sqlite), 9)
        self.assertIn("created_at", mysql.queries[1])
        self.assertIn("created_at", sqlite.queries[1])
        self.assertNotIn("sent_at", mysql.queries[1])
        self.assertNotIn("sent_at", sqlite.queries[1])

    async def test_transient_error_does_not_fall_back(self):
        db = _FakeDB("postgres", [TimeoutError("database timed out"), {"n": 8}])
        self.assertIsNone(await read_posts_count_from_db(db))
        self.assertEqual(len(db.queries), 1)

    async def test_none_row_is_unavailable_not_zero(self):
        db = _FakeDB("postgres", [None, {"n": 8}])
        self.assertIsNone(await read_posts_count_from_db(db))
        self.assertEqual(len(db.queries), 1)

    async def test_successful_zero_is_final(self):
        db = _FakeDB("postgres", [{"n": 0}, {"n": 8}])
        self.assertEqual(await read_posts_count_from_db(db), 0)
        self.assertEqual(len(db.queries), 1)

    async def test_native_time_syntax_for_mysql_and_sqlite(self):
        mysql = _FakeDB("mysql", [{"n": 2}])
        sqlite = _FakeDB("sqlite", [{"n": 4}])
        self.assertEqual(await read_posts_count_from_db(mysql, 2), 2)
        self.assertEqual(await read_posts_count_from_db(sqlite, 2), 4)
        self.assertIn("INTERVAL 2 HOUR", mysql.queries[0])
        self.assertIn("datetime('now', '-2 hours')", sqlite.queries[0])


if __name__ == "__main__":
    unittest.main()
