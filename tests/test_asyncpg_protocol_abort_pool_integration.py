"""Regression test for asyncpg pool recovery after a protocol abort.

This uses the CI-only PostgreSQL service. It deliberately aborts the underlying
protocol, returns the connection through RelaxBo's normal release path, and
proves the single-slot pool can acquire a replacement and execute SQL.

The broad unittest discovery run intentionally skips this class because that
step does not export RELAXBO_TEST_DATABASE_URL. The GitHub Actions workflow has
a dedicated "Test PostgreSQL protocol-abort pool recovery" step that supplies
the isolated CI PostgreSQL DSN and runs this file directly; the skip in the
aggregate run is therefore not the final coverage result.
"""
import asyncio
import os
import unittest
from unittest.mock import patch

try:
    import asyncpg
except ImportError:  # pragma: no cover - covered by CI dependency install
    asyncpg = None

import database


_DSN = os.getenv("RELAXBO_TEST_DATABASE_URL", "").strip()


@unittest.skipUnless(asyncpg is not None and _DSN, "requires CI PostgreSQL")
class AsyncpgProtocolAbortPoolIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_protocol_abort_returns_holder_and_allows_reacquire(self):
        pool = await asyncpg.create_pool(
            dsn=_DSN,
            min_size=1,
            max_size=1,
            command_timeout=5,
        )
        db = database.Database.__new__(database.Database)
        db._pool = pool
        db._pool_none_warned = False
        db._conn_last_used = {}

        try:
            conn = await asyncio.wait_for(pool.acquire(), timeout=5)
            # Match the transport-level abort path used by asyncpg when its
            # protocol enters an unrecoverable error state.
            conn._con._protocol.abort()

            # Exercise the application's real pool-return method rather than
            # calling asyncpg Pool.release() directly.
            with patch.object(database, "USE_POSTGRES", True), patch.object(
                database, "USE_MYSQL", False
            ):
                await asyncio.wait_for(db._return_connection(conn), timeout=5)

            # Allow the transport's connection_lost callback to run.
            await asyncio.sleep(0)

            replacement = await asyncio.wait_for(pool.acquire(), timeout=5)
            try:
                self.assertEqual(await replacement.fetchval("SELECT 1"), 1)
            finally:
                await pool.release(replacement)
        finally:
            # Pool.terminate() is synchronous and force-closes every holder;
            # asyncpg Pool has no wait_closed() method.
            pool.terminate()


if __name__ == "__main__":
    unittest.main()
