"""Regression tests for private backup file permissions."""
import os
import stat
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from database_backup import _restrict_backup_permissions


class BackupPermissionTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "POSIX file modes are required")
    def test_backup_files_are_restricted_to_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "backup.dump"
            path.write_bytes(b"private backup")
            os.chmod(path, 0o644)
            _restrict_backup_permissions(path)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX file modes are required")
    def test_backup_is_deleted_when_permissions_cannot_be_restricted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "unsafe.dump"
            path.write_bytes(b"private backup")
            with mock.patch("database_backup.os.chmod",
                            side_effect=OSError("permission denied")):
                with self.assertRaises(PermissionError):
                    _restrict_backup_permissions(path)
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
