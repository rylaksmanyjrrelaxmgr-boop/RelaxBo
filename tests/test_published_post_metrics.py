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
    async def test_postgres_counts_by_publication_time_first(self):
        db = _FakeDB("postgres", [{"n": 3}])

        result = await read_posts_count_from_db(db, hours=24)

        self.assertEqual(result, 3)
        self.assertEqual(len(db.queries), 1)
        self.assertIn("published_at", db.queries[0])
        self.assertIn("NOW() - INTERVAL '24 hours'", db.queries[0])
        self.assertNotIn("created_at", db.queries[0])

    async def test_transient_database_error_does_not_run_legacy_fallback(self):
        db = _FakeDB(
            "postgres",
            [TimeoutError("database connection timed out"), {"n": 8}],
        )

        result = await read_posts_count_from_db(db, hours=24)

        self.assertIsNone(result)
        self.assertEqual(len(db.queries), 1)
        self.assertIn("published_at", db.queries[0])

    async def test_none_row_is_unavailable_not_successful_zero(self):
        db = _FakeDB("postgres", [None, {"n": 8}])

        result = await read_posts_count_from_db(db, hours=24)

        self.assertIsNone(result)
        self.assertEqual(len(db.queries), 1)

    async def test_zero_value_is_not_replaced_by_another_mapping_key(self):
        db = _FakeDB("postgres", [{"n": 0, "count": 9}])

        result = await read_posts_count_from_db(db, hours=24)

        self.assertEqual(result, 0)
        self.assertEqual(len(db.queries), 1)

    async def test_successful_zero_does_not_fall_back_to_creation_time(self):
        db = _FakeDB("postgres", [{"n": 0}])

        result = await read_posts_count_from_db(db, hours=1)

        self.assertEqual(result, 0)
        self.assertEqual(len(db.queries), 1)
        self.assertIn("published_at", db.queries[0])

    async def test_missing_publication_column_uses_legacy_fallback(self):
        db = _FakeDB(
            "postgres",
            [RuntimeError("column published_at does not exist"), {"n": 5}],
        )

        result = await read_posts_count_from_db(db, hours=24)

        self.assertEqual(result, 5)
        self.assertEqual(len(db.queries), 2)
        self.assertIn("published_at", db.queries[0])
        self.assertIn("created_at", db.queries[1])

    async def test_mysql_and_sqlite_use_their_native_time_syntax(self):
        mysql = _FakeDB("mysql", [{"n": 2}])
        sqlite = _FakeDB("sqlite", [{"n": 4}])

        self.assertEqual(await read_posts_count_from_db(mysql, 2), 2)
        self.assertEqual(await read_posts_count_from_db(sqlite, 2), 4)
        self.assertIn("INTERVAL 2 HOUR", mysql.queries[0])
        self.assertIn("datetime('now', '-2 hours')", sqlite.queries[0])
        self.assertIn("published_at", mysql.queries[0])
        self.assertIn("published_at", sqlite.queries[0])

    async def test_all_query_variants_failing_returns_none(self):
        db = _FakeDB(
            "postgres",
            [
                RuntimeError("missing published_at"),
                RuntimeError("missing created_at"),
                RuntimeError("missing sent_at"),
            ],
        )

        self.assertIsNone(await read_posts_count_from_db(db, 24))


if __name__ == "__main__":
    unittest.main()
