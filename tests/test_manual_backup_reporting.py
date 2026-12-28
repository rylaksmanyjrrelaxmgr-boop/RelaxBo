"""Regression guards for manual backup result reporting."""
import ast
import gzip
import tempfile
import zlib
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ManualBackupReportingTests(unittest.TestCase):
    def test_gzip_backup_validator_checks_full_stream_and_crc(self):
        source = (ROOT / "handlers" / "handlers_callback.py").read_text(
            encoding="utf-8")
        tree = ast.parse(source)
        helper = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "_is_valid_gzip_backup")
        isolated = ast.Module(body=[helper], type_ignores=[])
        namespace = {"gzip": gzip, "zlib": zlib, "Path": Path}
        exec(compile(isolated, "handlers_callback.py", "exec"), namespace)
        validate = namespace["_is_valid_gzip_backup"]

        with tempfile.TemporaryDirectory() as tmp:
            valid = Path(tmp) / "valid.gz"
            with gzip.open(valid, "wb") as stream:
                stream.write(b"backup payload" * 100)
            self.assertTrue(validate(valid))

            truncated = Path(tmp) / "truncated.gz"
            truncated.write_bytes(valid.read_bytes()[:-5])
            self.assertFalse(validate(truncated))

            bad_crc = Path(tmp) / "bad-crc.gz"
            damaged = bytearray(valid.read_bytes())
            damaged[-8] ^= 0xFF
            bad_crc.write_bytes(damaged)
            self.assertFalse(validate(bad_crc))

    def test_manual_backup_waits_for_real_backup_result(self):
        source = (ROOT / "handlers" / "handlers_command.py").read_text(
            encoding="utf-8")
        tree = ast.parse(source)
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "backup")
        calls = [
            node for node in ast.walk(method)
            if isinstance(node, ast.Await)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "_do_backup"
        ]
        self.assertEqual(len(calls), 1)
        self.assertTrue(any(
            kw.arg == "force"
            and isinstance(kw.value, ast.Constant)
            and kw.value.value is True
            for kw in calls[0].value.keywords))
        self.assertFalse(any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "create_task"
            for node in ast.walk(method)))

    def test_backup_document_upload_has_dedicated_timeouts_and_diagnostics(self):
        source = (ROOT / "handlers" / "handlers_callback.py").read_text(
            encoding="utf-8")
        tree = ast.parse(source)
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_do_backup")
        send_calls = [
            node for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "send_document"
        ]
        self.assertEqual(len(send_calls), 1)
        timeout_values = {
            kw.arg: kw.value.value
            for kw in send_calls[0].keywords
            if kw.arg in {
                "read_timeout", "write_timeout",
                "connect_timeout", "pool_timeout",
            }
            and isinstance(kw.value, ast.Constant)
        }
        self.assertEqual(timeout_values, {
            "read_timeout": 90.0,
            "write_timeout": 120.0,
            "connect_timeout": 30.0,
            "pool_timeout": 20.0,
        })
        self.assertIn("BACKUP-UPLOAD-START", source)
        self.assertIn("BACKUP-UPLOAD-SUCCESS", source)
        self.assertIn("BACKUP-UPLOAD-FAILED", source)

    def test_backup_worker_returns_false_when_disabled_or_failed(self):
        source = (ROOT / "utils.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_do_backup")
        self.assertEqual(method.args.args[-1].arg, "force")
        self.assertIsInstance(method.args.defaults[-1], ast.Constant)
        self.assertIs(method.args.defaults[-1].value, False)
        returns = [
            node.value.value for node in ast.walk(method)
            if isinstance(node, ast.Return)
            and isinstance(node.value, ast.Constant)
        ]
        self.assertIn(False, returns)
        self.assertIn(True, returns)
        self.assertIn(
            "if not force and not await DB.get_auto_backup():", source)
        self.assertIn(
            "backup_file.stat().st_size <= 0", source)


if __name__ == "__main__":
    unittest.main()
