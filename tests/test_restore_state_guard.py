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


if __name__ == "__main__":
    unittest.main()
