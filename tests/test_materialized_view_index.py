import unittest
from unittest.mock import patch

import database


class _ExistingMaterializedViewConnection:
    def __init__(self):
        self.fetch_values = iter([1, 12])
        self.executed = []

    async def fetchval(self, query, *args):
        return next(self.fetch_values)

    async def execute(self, query, *args):
        self.executed.append(query)
        return "CREATE INDEX"


class _MaterializedViewDB:
    def __init__(self):
        self._mv_available = False
        self._mv_last_refresh_mono = 0


class MaterializedViewIndexTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_view_gets_user_id_index(self):
        conn = _ExistingMaterializedViewConnection()
        db = _MaterializedViewDB()

        with patch.object(database, "USE_POSTGRES", True):
            result = await database.Database._ensure_materialized_views_postgres(
                db, conn
            )

        self.assertTrue(result)
        self.assertTrue(db._mv_available)
        self.assertTrue(any(
            "CREATE UNIQUE INDEX IF NOT EXISTS" in query
            and "ON mv_active_user_limits(user_id)" in query
            for query in conn.executed
        ))


if __name__ == "__main__":
    unittest.main()
