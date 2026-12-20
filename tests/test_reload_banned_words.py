"""Regression tests for safe global banned-word reloads.

These tests use an in-memory fake connection and never touch a live database.
"""
import sys
import types
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch

from database_groups import GroupsMixin


class _FakeCache:
    def __init__(self):
        self.invalidations = 0

    async def invalidate(self, *args, **kwargs):
        self.invalidations += 1


class _FakeTime:
    @staticmethod
    def utc_now():
        return "2026-12-20T00:00:00+00:00"


class _FakeDB(GroupsMixin):
    def __init__(self, rows, *, postgres=False, mysql=False, max_words=10000):
        self.rows = [dict(row) for row in rows]
        self.CONFIG = SimpleNamespace(
            PRIMARY_OWNER_ID=42,
            MAX_GLOBAL_BANNED_WORDS=max_words,
        )
        self.TimeUtils = _FakeTime()
        self.USE_POSTGRES = postgres
        self.USE_MYSQL = mysql
        self.CACHE_AVAILABLE = True
        self.banned_words_cache = _FakeCache()
        self.invalidated_local = 0
        self.executemany_sql = []
        self.deleted = False

    @asynccontextmanager
    async def transaction(self):
        yield object()

    def _prepare_query(self, query):
        return query

    async def _fetchall_with_conn(self, conn, query, *args):
        self.assert_query = query
        if "SELECT word FROM banned_words" in query:
            return [
                {"word": row["word"]}
                for row in self.rows if row["chat_id"] == -1
            ]
        raise AssertionError("Unexpected query: " + query)

    async def _executemany_with_conn(self, conn, query, rows):
        self.executemany_sql.append(query)
        if query.lstrip().upper().startswith("DELETE"):
            self.deleted = True
            raise AssertionError("Reload must never delete existing words")
        for word, chat_id, added_by, added_at in rows:
            if not any(
                row["word"] == word and row["chat_id"] == chat_id
                for row in self.rows
            ):
                self.rows.append({
                    "word": word,
                    "chat_id": chat_id,
                    "added_by": added_by,
                    "added_at": added_at,
                })

    async def _invalidate_banned_words_local_cache(self, chat_id=None):
        self.invalidated_local += 1


class ReloadBannedWordsTests(unittest.IsolatedAsyncioTestCase):
    async def _run_reload(self, words, db):
        module = types.ModuleType("banned_words")
        module.BANNED_WORDS = words
        with patch("importlib.reload", side_effect=lambda value: value):
            with patch.dict(sys.modules, {"banned_words": module}):
                return await db.reload_banned_words()

    async def test_reload_preserves_admin_rows_and_adds_only_missing_words(self):
        db = _FakeDB([
            {"word": "manual-admin-word", "chat_id": -1, "added_by": 7},
            {"word": "already-static", "chat_id": -1, "added_by": 42},
            {"word": "group-only-word", "chat_id": -100, "added_by": 8},
        ])
        self.assertTrue(await self._run_reload(
            ["already-static", "new-word", "new-word", "x", None, "  "], db
        ))

        global_rows = [row for row in db.rows if row["chat_id"] == -1]
        self.assertEqual(
            {row["word"] for row in global_rows},
            {"manual-admin-word", "already-static", "new-word"},
        )
        self.assertEqual(
            next(row for row in global_rows if row["word"] == "manual-admin-word")["added_by"],
            7,
        )
        self.assertEqual(
            next(row for row in global_rows if row["word"] == "new-word")["added_by"],
            42,
        )
        self.assertTrue(
            any(row["word"] == "group-only-word" and row["chat_id"] == -100
                for row in db.rows)
        )
        self.assertFalse(db.deleted)
        self.assertEqual(db.invalidated_local, 1)
        self.assertEqual(db.banned_words_cache.invalidations, 1)

    async def test_reload_uses_backend_specific_insert_syntax(self):
        cases = (
            (_FakeDB([], postgres=True), "ON CONFLICT (word, chat_id) DO NOTHING"),
            (_FakeDB([], mysql=True), "ON DUPLICATE KEY UPDATE word = word"),
            (_FakeDB([]), "INSERT OR IGNORE"),
        )
        for db, expected_sql in cases:
            with self.subTest(expected_sql=expected_sql):
                self.assertTrue(await self._run_reload(["safe-word"], db))
                self.assertIn(expected_sql, db.executemany_sql[0])
                self.assertEqual(
                    [row["word"] for row in db.rows if row["chat_id"] == -1],
                    ["safe-word"],
                )

    async def test_reload_respects_global_limit_without_deleting_existing_rows(self):
        db = _FakeDB([
            {"word": "admin-one", "chat_id": -1, "added_by": 7},
            {"word": "admin-two", "chat_id": -1, "added_by": 8},
        ], max_words=2)
        self.assertTrue(await self._run_reload(["new-static-word"], db))
        self.assertEqual(
            {row["word"] for row in db.rows if row["chat_id"] == -1},
            {"admin-one", "admin-two"},
        )
        self.assertEqual(db.executemany_sql, [])
        self.assertFalse(db.deleted)

    async def test_empty_static_list_is_a_safe_noop(self):
        db = _FakeDB([
            {"word": "manual-admin-word", "chat_id": -1, "added_by": 7},
        ])
        self.assertTrue(await self._run_reload([], db))
        self.assertEqual(len(db.rows), 1)
        self.assertEqual(db.executemany_sql, [])
        self.assertEqual(db.invalidated_local, 0)
        self.assertFalse(db.deleted)


if __name__ == "__main__":
    unittest.main()
