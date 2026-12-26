"""Regression test that DB diagnostic sections use bounded concurrency."""

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import db_diagnostics


class DBSectionsConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_build_sections_runs_at_most_two_db_sections_at_once(self):
        active = 0
        maximum = 0

        async def measured(result):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            try:
                await asyncio.sleep(0.01)
                return result
            finally:
                active -= 1

        async def metadata():
            return await measured({
                "size_display": "0 B",
                "current_schema": "public",
                "schemas": [],
                "database_name": "test",
            })

        async def tables_health():
            return await measured(([], []))

        async def activity(**kwargs):
            return await measured({
                "long_tx": 0, "idle_tx": 0,
                "vacuum_running": 0,
                "total_connections": 0,
            })

        async def pg_settings():
            return await measured({})

        async def table_sizes(**kwargs):
            return await measured([])

        async def cleanup_status():
            return await measured([])

        async def table_names():
            return await measured([])

        async def indexes(tables):
            return await measured({})

        patches = [
            patch.object(db_diagnostics, "_get_db_metadata", new=metadata),
            patch.object(db_diagnostics, "_get_all_tables_health", new=tables_health),
            patch.object(db_diagnostics, "_get_activity_stats", new=activity),
            patch.object(db_diagnostics, "_get_pg_settings", new=pg_settings),
            patch.object(db_diagnostics, "_get_table_sizes", new=table_sizes),
            patch.object(db_diagnostics, "_get_cleanup_status", new=cleanup_status),
            patch.object(db_diagnostics, "_get_all_table_names", new=table_names),
            patch.object(db_diagnostics, "_get_indexes", new=indexes),
            patch.object(db_diagnostics, "format_active_db_line", return_value=""),
            patch.object(db_diagnostics, "_get_all_configured_databases", return_value=[]),
            patch.object(db_diagnostics, "_calc_technical_score", return_value=(100, 0, 0, 0)),
            patch.object(db_diagnostics, "_is_postgres", return_value=False),
            patch.object(db_diagnostics, "_get_db_type", return_value="SQLITE"),
            patch.object(db_diagnostics, "_now_iso", return_value="test"),
            patch.object(db_diagnostics, "preview_maintenance", new=AsyncMock(return_value={})),
            patch.object(db_diagnostics, "format_maintenance_preview", return_value=""),
        ]

        for item in patches:
            item.start()
        try:
            sections = await db_diagnostics._build_sections(
                include_probes=False
            )
        finally:
            for item in reversed(patches):
                item.stop()

        self.assertTrue(sections)
        self.assertGreater(maximum, 1)
        self.assertLessEqual(maximum, 2)


if __name__ == "__main__":
    unittest.main()
