"""Safety tests for legacy backup gzip decompression."""
import gzip
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import database_backup


class BackupGzipLimitTests(unittest.TestCase):
    def test_expanded_size_limit_is_enforced_and_partial_file_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "payload.gz"
            with gzip.open(source, "wb") as handle:
                handle.write(b"x" * 128)

            created = {}
            real_mkstemp = tempfile.mkstemp

            def tracked_mkstemp(*args, **kwargs):
                fd, name = real_mkstemp(*args, **kwargs)
                created["path"] = Path(name)
                return fd, name

            with patch.object(database_backup, "_MAX_DECOMPRESSED_BYTES", 32), \
                 patch.object(database_backup.tempfile, "mkstemp",
                              side_effect=tracked_mkstemp):
                with self.assertRaises(ValueError):
                    database_backup._decompress_gzip_limited(source)

            self.assertIn("path", created)
            self.assertFalse(created["path"].exists())

    def test_valid_gzip_is_decompressed_to_unique_temp_file(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "payload.gz"
            expected = b"safe backup data"
            with gzip.open(source, "wb") as handle:
                handle.write(expected)

            target = database_backup._decompress_gzip_limited(source)
            try:
                self.assertNotEqual(target, source.with_suffix(""))
                self.assertEqual(target.read_bytes(), expected)
            finally:
                target.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
