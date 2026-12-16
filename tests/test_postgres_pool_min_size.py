"""Regression guard for the PostgreSQL build-time pool patch."""
from pathlib import Path
import unittest


class PostgresPoolMinSizeTests(unittest.TestCase):
    def test_build_patch_respects_configured_minimum(self):
        patch = Path("fix_pool_headroom_v9738.py").read_text(encoding="utf-8")
        self.assertIn(
            '_DB_MIN_NEW = r\'\'\'                "min_size": '
            'min(max(1, self._min_connections), self._max_connections),',
            patch,
        )
        self.assertIn(
            'f"(min={min(max(1, self._min_connections), self._max_connections)}, "',
            patch,
        )
        source = Path("database.py").read_text(encoding="utf-8")
        self.assertIn('"min_size": min(max(1, self._min_connections), self._max_connections),', source)


if __name__ == "__main__":
    unittest.main()
