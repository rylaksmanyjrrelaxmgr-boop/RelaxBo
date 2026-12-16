import sqlite3
import tempfile
import unittest
from pathlib import Path

from database_backup import _atomic_restore_sqlite


class AtomicSQLiteRestoreTests(unittest.TestCase):
    def test_valid_staged_database_replaces_live_database(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "backup.db"
            destination = root / "live.db"

            with sqlite3.connect(source) as db:
                db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, value TEXT)")
                db.execute("INSERT INTO items(value) VALUES ('restored')")

            with sqlite3.connect(destination) as db:
                db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, value TEXT)")
                db.execute("INSERT INTO items(value) VALUES ('old')")

            _atomic_restore_sqlite(source, destination)

            with sqlite3.connect(destination) as db:
                self.assertEqual(
                    db.execute("SELECT value FROM items").fetchall(),
                    [("restored",)],
                )
            self.assertEqual(
                sorted(p.name for p in root.iterdir()),
                ["backup.db", "live.db"],
            )

    def test_invalid_backup_keeps_live_database_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "invalid.db"
            destination = root / "live.db"
            source.write_bytes(b"not a sqlite database")

            with sqlite3.connect(destination) as db:
                db.execute("CREATE TABLE items (value TEXT)")
                db.execute("INSERT INTO items VALUES ('keep-me')")

            with self.assertRaises(sqlite3.DatabaseError):
                _atomic_restore_sqlite(source, destination)

            with sqlite3.connect(destination) as db:
                self.assertEqual(
                    db.execute("SELECT value FROM items").fetchall(),
                    [("keep-me",)],
                )
            self.assertEqual(
                sorted(p.name for p in root.iterdir()),
                ["invalid.db", "live.db"],
            )


if __name__ == "__main__":
    unittest.main()
