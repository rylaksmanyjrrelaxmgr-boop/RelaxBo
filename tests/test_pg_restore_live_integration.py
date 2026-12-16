"""Live PostgreSQL integration tests for the SQLite restore path.

These tests run only when CI supplies an isolated DATABASE_URL. They create
and drop one uniquely named table in that database; never point this job at
production credentials or a shared database.
"""
import asyncio
import importlib.util
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

try:
    import asyncpg
except ImportError:  # pragma: no cover - exercised only in configured CI
    asyncpg = None

_MODULE_PATH = (Path(__file__).resolve().parents[1]
                / "handlers" / "pg_restore_fix.py")
_SPEC = importlib.util.spec_from_file_location(
    "pg_restore_fix_live_integration", _MODULE_PATH)
pg_restore_fix = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(pg_restore_fix)

_DSN = os.getenv("RELAXBO_TEST_DATABASE_URL", "").strip()
_TABLE = "relaxbo_ci_restore_items"


@unittest.skipUnless(asyncpg is not None and _DSN,
                     "requires isolated PostgreSQL CI service")
class PostgreSQLRestoreLiveTests(unittest.TestCase):
    def setUp(self):
        asyncio.run(self._set_up())

    def tearDown(self):
        asyncio.run(self._tear_down())

    async def _set_up(self):
        conn = await asyncpg.connect(_DSN)
        try:
            await conn.execute(f'DROP TABLE IF EXISTS "{_TABLE}"')
            await conn.execute(
                f'CREATE TABLE "{_TABLE}" ('
                "id BIGSERIAL PRIMARY KEY, value BIGINT NOT NULL)")
            await conn.execute(
                f'INSERT INTO "{_TABLE}" (value) VALUES (999)')
        finally:
            await conn.close()

    async def _tear_down(self):
        conn = await asyncpg.connect(_DSN)
        try:
            await conn.execute(f'DROP TABLE IF EXISTS "{_TABLE}"')
        finally:
            await conn.close()

    def _source(self, rows):
        temp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        temp.close()
        path = Path(temp.name)
        conn = sqlite3.connect(path)
        try:
            conn.execute(
                f'CREATE TABLE "{_TABLE}" (id INTEGER PRIMARY KEY, value INTEGER NOT NULL)')
            conn.executemany(
                f'INSERT INTO "{_TABLE}" (id, value) VALUES (?, ?)', rows)
            conn.commit()
        finally:
            conn.close()
        self.addCleanup(path.unlink, missing_ok=True)
        return path

    def test_restore_replaces_rows_and_advances_serial_sequence(self):
        source = self._source([(10, 100), (11, 110)])
        result = asyncio.run(pg_restore_fix._restore_sqlite(source, _DSN))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["verify"][_TABLE], (2, 2))

        async def verify():
            conn = await asyncpg.connect(_DSN)
            try:
                rows = await conn.fetch(
                    f'SELECT id, value FROM "{_TABLE}" ORDER BY id')
                next_id = await conn.fetchval(
                    f'INSERT INTO "{_TABLE}" (value) VALUES (120) RETURNING id')
                return [(r["id"], r["value"]) for r in rows], next_id
            finally:
                await conn.close()

        rows, next_id = asyncio.run(verify())
        self.assertEqual(rows, [(10, 100), (11, 110)])
        self.assertEqual(next_id, 12)

    def test_failed_insert_rolls_back_truncate_and_partial_copy(self):
        source = self._source([(10, 100), (11, "not-an-integer")])
        # Conversion fails after TRUNCATE but still inside the transaction;
        # the exception type is ValueError before asyncpg.executemany is reached.
        with self.assertRaises(ValueError):
            asyncio.run(pg_restore_fix._restore_sqlite(source, _DSN))

        async def verify():
            conn = await asyncpg.connect(_DSN)
            try:
                return await conn.fetch(
                    f'SELECT id, value FROM "{_TABLE}" ORDER BY id')
            finally:
                await conn.close()

        rows = asyncio.run(verify())
        self.assertEqual([(r["id"], r["value"]) for r in rows], [(1, 999)])


if __name__ == "__main__":
    unittest.main()
