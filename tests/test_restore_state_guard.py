"""Regression guards for destructive restore error handling."""
from pathlib import Path
import unittest


class RestoreStateGuardTests(unittest.TestCase):
    def test_sqlite_restore_state_is_initialized_before_any_guarded_failure(self):
        source = (Path(__file__).resolve().parents[1]
                  / "handlers" / "handlers_callback.py").read_text(
                      encoding="utf-8")
        marker = 'if _db_type != "sqlite":'
        start = source.index(marker)
        end = source.index('if data == CB.ADMIN_RAM:', start)
        restore_branch = source[start:end]
        state_init = restore_branch.index("db_closed = False")
        first_try = restore_branch.index("try:")
        self.assertLess(
            state_init, first_try,
            "db_closed must be initialized before operations that can fail")

    def test_compressed_sqlite_backups_are_selectable_for_restore(self):
        source = (Path(__file__).resolve().parents[1]
                  / "handlers" / "handlers_callback.py").read_text(
                      encoding="utf-8")
        self.assertIn('"backup_*.db.gz"', source)
        self.assertIn(r'db\.gz', source)
        self.assertIn('gzip.open(backup_file, "rb")', source)
        self.assertIn('"PRAGMA quick_check"', source)

    def test_postgres_restore_verifies_rows_inside_transaction_without_cascade(self):
        source = (Path(__file__).resolve().parents[1]
                  / "handlers" / "pg_restore_fix.py").read_text(
                      encoding="utf-8")
        start = source.index("async def _restore_sqlite(")
        end = source.index("# ═", start)
        restore = source[start:end]
        transaction_start = restore.index("async with conn.transaction():")
        verification = restore.index("verify = {}")
        transaction_end = restore.index("\n        parts = []", verification)
        self.assertLess(transaction_start, verification)
        self.assertLess(verification, transaction_end)
        self.assertNotIn("RESTART IDENTITY", restore)
        self.assertIn("لا توجد جداول مشتركة", restore)
        sequence_logic = restore[restore.index("# إصلاح sequences"):transaction_end]
        self.assertIn("raise RuntimeError(", sequence_logic)
        self.assertIn("أُلغيت الاستعادة", sequence_logic)
        # setval is not transactional in PostgreSQL; rollback safety requires
        # never lowering a sequence that may belong to the pre-restore data.
        self.assertIn("pg_sequence_last_value($1::regclass)", sequence_logic)
        self.assertIn("GREATEST(", sequence_logic)
        self.assertNotIn("sequence_warnings", restore)
        self.assertNotIn("logger.warning", sequence_logic)


if __name__ == "__main__":
    unittest.main()
